import json
import re
import ast
import sys
from typing import List, Dict, Any


# DeepSeek's native tool-call syntax. The model understands the task perfectly — the tool and
# parameter names it emits are OURS, verbatim — it just answers in the format it was trained to
# emit instead of the {"action": …} block this pipeline asks for:
#
#   <｜｜DSML｜｜tool_calls>
#   <｜｜DSML｜｜invoke name="get_jira_issue">
#   <｜｜DSML｜｜parameter name="issue_key" string="true">PLRS-55</｜｜DSML｜｜parameter>
#   </｜｜DSML｜｜invoke>
#   </｜｜DSML｜｜tool_calls>
#
# It recovers on the next turn when the parse fails ("I need to respond with exactly one action
# in JSON format"), so this is not fatal — it just burns a step every time, and PLRS-55's
# Prometheus ran out of budget doing exactly that. Translating is faithful rather than lenient:
# the names are already the pipeline's own, so nothing is being guessed.
_DSML_INVOKE = re.compile(r'<[^>]*DSML[^>]*invoke\s+name="([^"]+)"\s*>(.*?)</[^>]*DSML[^>]*invoke>',
                          re.DOTALL)
_DSML_PARAM = re.compile(r'<[^>]*DSML[^>]*parameter\s+name="([^"]+)"[^>]*>(.*?)</[^>]*DSML[^>]*parameter>',
                         re.DOTALL)


def _dsml_to_action_json(text: str) -> str:
    """Rewrite any DeepSeek DSML tool-call block into this pipeline's {"action", "args"} JSON."""
    def one(match):
        tool, body = match.group(1), match.group(2)
        args = {}
        for name, value in _DSML_PARAM.findall(body):
            raw = value.strip()
            try:                      # a nested object/array/number arrives as its literal text
                args[name] = json.loads(raw)
            except (ValueError, TypeError):
                args[name] = raw
        return json.dumps({"action": tool, "args": args}, ensure_ascii=False)

    return _DSML_INVOKE.sub(one, text)


# A third shape from the same family — plain XML-ish tags, no DSML markers, args as a JSON blob:
#
#   <tools>
#   <tool_name>get_jira_issue</tool_name>
#   <args>
#   {"issue_key": "PLRS-23"}
#   </args>
#   </tools>
#
# Athena emitted this on PLRS-23 and produced nothing for three turns until the no-action cap
# ended the round — the tool name and the argument names were ours, exactly right, in a wrapper
# the parser did not know. Same reasoning as DSML: translating is faithful, not lenient.
_XML_TOOL = re.compile(
    r"<tool_name>\s*([A-Za-z_][\w]*)\s*</tool_name>\s*(?:<args>\s*(.*?)\s*</args>)?",
    re.DOTALL)


def _xml_tool_to_action_json(text: str) -> str:
    def one(match):
        tool, raw = match.group(1), (match.group(2) or "").strip()
        args = {}
        if raw:
            try:
                parsed = json.loads(raw)
                args = parsed if isinstance(parsed, dict) else {"value": parsed}
            except (ValueError, TypeError):
                try:
                    parsed = ast.literal_eval(raw)
                    args = parsed if isinstance(parsed, dict) else {"value": parsed}
                except (ValueError, SyntaxError):
                    return match.group(0)      # unparseable args — leave it for the retry prompt
        return json.dumps({"action": tool, "args": args}, ensure_ascii=False)

    return _XML_TOOL.sub(one, text)


# The other format DeepSeek reaches for when it does not emit the {"action": …} block: a prose
# "action" written as markdown, with OUR tool name and OUR argument names, just not as JSON.
#
#   I'll start by setting up the workspace and reading the test design CSV for PLRS-55.
#
#   **Action:** `git_setup_workspace`
#   **Args:** `{"issue_key": "PLRS-55"}`
#
# This is worse than the DSML case because it is a perfect deadlock rather than a wasted step:
# nothing parses, so no tool runs, so no tool result is appended, so the next turn's input is
# byte-identical and the model replies identically. PLRS-55's Artemis did this 50 times in a row
# and produced nothing at all. Translating is faithful for the same reason DSML is — the names are
# already the pipeline's own — and it runs ONLY as a last resort, after the real parsers found
# nothing, so it can never override a well-formed action.
_MD_ACTION_RE = re.compile(
    r"\*{0,2}\s*Action\s*\*{0,2}\s*:\s*\*{0,2}\s*[`'\"]?([A-Za-z_][A-Za-z0-9_]*)[`'\"]?",
    re.IGNORECASE)
_MD_ARGS_RE = re.compile(r"\*{0,2}\s*Arg(?:ument)?s?\s*\*{0,2}\s*:", re.IGNORECASE)


def _markdown_action_to_action_json(text: str) -> Dict[str, Any]:
    """Read a `**Action:** tool` / `**Args:** {...}` block as an action dict. {} if absent."""
    match = _MD_ACTION_RE.search(text)
    if not match:
        return {}
    tool = match.group(1)
    if tool.lower() in ("none", "null", "n", "a"):     # "**Action:** none" is not a tool call
        return {}

    args: Dict[str, Any] = {}
    rest = text[match.end():]
    args_match = _MD_ARGS_RE.search(rest)
    if args_match:
        tail = rest[args_match.end():]
        brace = tail.find("{")
        if brace != -1:
            try:
                obj, _ = json.JSONDecoder().raw_decode(tail[brace:])
                if isinstance(obj, dict):
                    args = obj
            except ValueError:
                pass                                    # no args is still a valid call
    return {"action": tool, "args": args}


def sanitize_json_input(raw_text: str) -> str:
    """Cleans LLM response to produce extractable JSON (strips markdown, fixes quotes)."""
    raw_text = _xml_tool_to_action_json(_dsml_to_action_json(raw_text))
    # 1. Markdown Cleanup
    clean_text = re.sub(r'^```json\s*', '', raw_text, flags=re.MULTILINE)
    clean_text = re.sub(r'^```\s*', '', clean_text, flags=re.MULTILINE)
    clean_text = re.sub(r'```$', '', clean_text, flags=re.MULTILINE)

    # 2. Triple Quote Fix
    def fix_triple_quotes(match):
        content = match.group(1).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        return f'"{content}"'

    clean_text = re.sub(r'"""(.*?)"""', fix_triple_quotes, clean_text, flags=re.DOTALL)
    clean_text = clean_text.strip()

    # 3. Python Dict -> JSON Auto-Fix
    try:
        py_compatible_text = clean_text.replace("true", "True").replace("false", "False").replace("null", "None")
        parsed = ast.literal_eval(py_compatible_text)
        if isinstance(parsed, (dict, list)):
            return json.dumps(parsed)
    except Exception as e:
        print(f"⚠️ [Sanitize] AST Parse Failed: {e}", file=sys.stderr)

    # 4. Fallback: Regex Fix (อาจทำลาย string ที่มี " ซ้อนอยู่ข้างใน — ใช้เฉพาะตอนจำเป็น)
    clean_text = re.sub(r"(?<=[\{\[\,\:])\s*'(?![s\w])", ' "', clean_text)
    clean_text = re.sub(r"(?<![s\w])'\s*(?=[\}\]\,\:])", '" ', clean_text)

    return clean_text


def extract_all_jsons(text: str) -> List[Dict[str, Any]]:
    """
    Robust JSON extractor — scans text for all JSON objects that contain an 'action' key.
    Falls back to ast.literal_eval for Python-style dict strings.
    """
    # The agent loops scan the raw reply with THIS function, not through sanitize_json_input,
    # so the DSML translation has to happen here too or a tool call still reads as prose.
    if "DSML" in text:
        text = _dsml_to_action_json(text)
    if "<tool_name>" in text:
        text = _xml_tool_to_action_json(text)
    results = []
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        try:
            search = re.search(r"\{", text[pos:])
            if not search:
                break
            start_index = pos + search.start()
            obj, end_index = decoder.raw_decode(text, idx=start_index)
            if isinstance(obj, dict) and "action" in obj:
                results.append(obj)
            pos = end_index
        except Exception:
            pos += 1

    if not results:
        try:
            matches = re.findall(r"(\{.*?\})", text, re.DOTALL)
            for match in matches:
                try:
                    clean = match.replace("true", "True").replace("false", "False").replace("null", "None")
                    obj = ast.literal_eval(clean)
                    if isinstance(obj, dict) and "action" in obj:
                        results.append(obj)
                except Exception:
                    continue
        except Exception:
            pass

    # LAST RESORT: the model described the call in markdown instead of emitting JSON. Only reached
    # when every parser above found nothing, so a well-formed action always wins over this.
    if not results:
        md = _markdown_action_to_action_json(text)
        if md:
            results.append(md)

    return results
