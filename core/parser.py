import json
import re
import ast
import sys
import logging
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
# The invoke's own closing tag is optional when the BLOCK is closed: Ares dropped `</invoke>` and
# went straight to `</calls>` in 8 recorded replies (ONODE-32 r2, 8–10 Nov 2026 — the round that
# stalled after 3 probes), each a complete, named call. A reply that ends with NEITHER close was
# cut (the output cap) and is never read as a call: its last value is not what the model meant.
_DSML_INVOKE = re.compile(r'<[^>]*DSML[^>]*invoke\s+name="([^"]+)"\s*>(.*?)'
                          r'(?:</[^>]*DSML[^>]*invoke>|(?=</[^>]*DSML[^>]*calls>))',
                          re.DOTALL)
_DSML_PARAM = re.compile(r'<[^>]*DSML[^>]*parameter\s+name="([^"]+)"[^>]*>(.*?)</[^>]*DSML[^>]*parameter>',
                         re.DOTALL)
# A fourth shape: the VALUE in the `string` attribute and the tag never opened, closed by a bare
# `</｜｜DSML｜｜>` —  <｜｜DSML｜｜ parameter name="file_path" string="tests/x.spec.ts"</｜｜DSML｜｜>
# The parameter regex above never matched it, so the call ran with NO arguments; ONODE-10's
# Artemis repeated `read_file()` missing file_path until all 50 steps were gone (3 Nov 2026).
_DSML_PARAM_ATTR = re.compile(r'<[^<>]*DSML[^<>]*parameter\s+name="([^"]+)"\s+string="([^"]*)"\s*</[^<>]*DSML[^<>]*>')
# A fifth shape (Ares on ONODE-14, 5 Nov 2026): the parameters RUN ON — the close tag of one is
# fused with the open tag of the next, so only the first ever closes properly:
#   <parameter name="method" string="true">POST</｜｜DSML｜｜ parameter name="path" string="true">/passes/quote</…>
# The regex above matched one parameter and the call ran as probe(method="POST") — "missing
# 'path'" five turns in a row. This one reads every `name="…" …>value` up to the next tag.
# The value runs to the next DSML TAG, not the next "<": Ares on ONODE-53 (10 Nov 2026) sent
# body {"plate":"<b>x</b>"} and it arrived cut at the "<" as the string '{"…","plate":"' — the
# server answered 415 and an XSS probe tested nothing. A value may hold markup; only a tag carrying
# the DSML marker ends it.
_DSML_TAG = r'</?[^<>]*DSML'
_DSML_PARAM_RUNON = re.compile(r'parameter\s+name="([^"]+)"(?:\s+string="[^"]*")?\s*>((?:(?!'
                               + _DSML_TAG + r')[\s\S])*)')
# A sixth shape (Artemis on ONODE-24, 6 Nov 2026, 8 of 48 replies): the VALUE sits in the `string`
# attribute whose quote never closes and whose tag never opens — straight into the close tag:
#   <｜｜DSML｜｜ parameter name="file_path" string="tests/node_demo/ONODE-15.spec.ts</｜｜DSML｜｜ parameter>
# None of the shapes above read it, so read_file ran with no file_path, the model saw the error
# and re-sent the same shape — eight turns. The value runs from the open quote to the `</`.
_DSML_PARAM_OPENQUOTE = re.compile(r'parameter\s+name="([^"]+)"\s+string="([^"<>]+?)\s*</')


def _unwrap_action_envelope(tool, args):
    """A translated call whose `args` are themselves an {"action", "args"} envelope, flattened.

    The model sometimes answers in a tool-call syntax of its own while filling the PARAMETERS
    with this pipeline's field names, so a translator produces:
        {"action": "get_jira_issue", "args": {"action": "get_jira_issue", "args": {...}}}
    and the tool rejects it — `[ERROR] Invalid arguments: ['action', 'args']`. Measured on
    logs/history 31 Oct 2026: 3 of 18 recorded DSML responses, and the only ones that cost a
    turn (the other 15 translated correctly and the loop advanced).

    Unwrapping is faithful rather than lenient, for the same reason the translators themselves
    are: the tool name and the argument names inside are already the pipeline's own. Both
    translators call this, so the rule exists once.
    """
    inner = args.get("args") if isinstance(args, dict) else None
    if isinstance(inner, dict) and set(args) <= {"action", "args"}:
        return (args.get("action") or tool), inner
    return tool, args


def _dsml_to_action_json(text: str) -> str:
    """Rewrite any DeepSeek DSML tool-call block into this pipeline's {"action", "args"} JSON."""
    def one(match):
        tool, body = match.group(1), match.group(2)
        args = {}
        for name, value in _DSML_PARAM.findall(body):
            raw = value.strip()
            if re.search(r'parameter\s+name=', raw):
                # a run-on: this "value" swallowed the next parameters' tags — keep only the text
                # before the first tag; the run-on pass below reads the rest
                raw = re.split(_DSML_TAG, raw, maxsplit=1)[0].strip()
            try:                      # a nested object/array/number arrives as its literal text
                args[name] = json.loads(raw)
            except (ValueError, TypeError):
                args[name] = raw
        for name, value in _DSML_PARAM_ATTR.findall(body):
            # "true"/"false" there is the usual type flag, not a value — nothing to recover
            if name not in args and value not in ("true", "false"):
                args[name] = value
        for name, value in _DSML_PARAM_OPENQUOTE.findall(body):
            if name not in args and value not in ("true", "false"):
                args[name] = value
        for name, value in _DSML_PARAM_RUNON.findall(body):
            if name not in args and value.strip():
                raw = value.strip()
                try:
                    args[name] = json.loads(raw)
                except (ValueError, TypeError):
                    args[name] = raw
        tool, args = _unwrap_action_envelope(tool, args)
        return json.dumps({"action": tool, "args": args}, ensure_ascii=False)

    out = _DSML_INVOKE.sub(one, text)
    if "DSML" in out:
        out = _dsml_envelope_fallback(out)
    return out


# A seventh shape (Aegis on SEC-ONODE-16-2, 8 Nov 2026 — the round stalled on it, 3 turns, no
# action): the model writes this pipeline's ENVELOPE fields as the tags themselves, and the tool's
# name sits nowhere but in the `action` value. The `invoke` carries a parameter's name and a
# `string=` flag, so the invoke regex above never matches; the tags run on:
#   <｜｜DSML｜｜ invoke name="args" string="false">{"status": "open"}</｜｜DSML｜｜ parameter>
#   <｜｜DSML｜｜ parameter name="action" string="true">list_findings</｜｜DSML｜｜ parameter>
#   <｜｜DSML｜｜ invoke name="action" string="true">list_findings</｜｜DSML｜｜ parameter name="args" …>{…}
# Faithful for the same reason as the others: "action" and "args" are the pipeline's own words.
_DSML_ENVELOPE = re.compile(r'(?:invoke|parameter)\s+name="(action|args)"(?:\s+string="[^"]*")?\s*>([^<]*)')


def _dsml_envelope_fallback(text: str) -> str:
    found = {}
    for name, value in _DSML_ENVELOPE.findall(text):
        raw = value.strip()
        if raw and name not in found:
            found[name] = raw
    tool = found.get("action", "")
    if not re.fullmatch(r"[A-Za-z_][\w.]*", tool or ""):
        return text
    args = {}
    if "args" in found:
        try:
            args = json.loads(found["args"])
        except (ValueError, TypeError):
            return text                        # an args blob we cannot read: leave it, guess nothing
        if not isinstance(args, dict):
            return text
    return text + "\n" + json.dumps({"action": tool, "args": args}, ensure_ascii=False)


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
# …and the args inside come BOTH ways — a JSON blob, or one XML element per argument:
#
#   <args>{"issue_key": "PLRS-23"}</args>      <args><issue_key>PLRS-23</issue_key></args>
#
# Athena produced the first on one run and the second on the very next, so handling only one of
# them buys a single retry and nothing more.
# …and the tool name arrives under either tag. Athena answered PLRS-81 with
#   <tool_operation><action>get_jira_issue</action><args><issue_key>PLRS-81</issue_key></args></tool_operation>
# — same wrapper family, `<action>` instead of `<tool_name>`, and it repeated it until the
# no-action cap ended the round without a single test case written.
_XML_TOOL = re.compile(
    r"<(?:tool_name|action)>\s*([A-Za-z_][\w]*)\s*</(?:tool_name|action)>\s*"
    r"(?:<args>\s*(.*?)\s*</args>)?",
    re.DOTALL)
_XML_ARG = re.compile(r"<([A-Za-z_][\w]*)>\s*(.*?)\s*</\1>", re.DOTALL)


def _xml_tool_to_action_json(text: str) -> str:
    def one(match):
        tool, raw = match.group(1), (match.group(2) or "").strip()
        args = {}
        if raw:
            for loads in (json.loads, ast.literal_eval):
                try:
                    parsed = loads(raw)
                except (ValueError, TypeError, SyntaxError):
                    continue
                args = parsed if isinstance(parsed, dict) else {"value": parsed}
                break
            else:
                pairs = _XML_ARG.findall(raw)
                if not pairs:
                    return match.group(0)   # unparseable — leave it for the retry prompt
                for name, value in pairs:
                    try:                    # a nested object/array/number arrives as literal text
                        args[name] = json.loads(value)
                    except (ValueError, TypeError):
                        args[name] = value
        tool, args = _unwrap_action_envelope(tool, args)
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


_PY_LITERAL_OUTSIDE_STRINGS = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\b(true|false|null)\b')


def _json_literals_to_python(text: str) -> str:
    """`true`/`false`/`null` → `True`/`False`/`None` OUTSIDE string literals only. The old blanket
    str.replace also rewrote them INSIDE strings: ONODE-32 (7 Nov 2026) appended the card's literal
    'PASSES_GET_TXN_ID_VISIBLE=false' to the contract ten times and every copy arrived as '=False'
    (and 'nullable' would arrive as 'Noneable') — the gate kept saying the literal was missing."""
    def sub(m):
        lit = m.group(1)
        if lit is None:
            return m.group(0)                  # a quoted string: untouched
        return {"true": "True", "false": "False", "null": "None"}[lit]
    return _PY_LITERAL_OUTSIDE_STRINGS.sub(sub, text)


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

    # 3. Python Dict -> JSON Auto-Fix — only when the text is NOT already valid JSON (valid JSON is
    #    returned as it is: re-encoding it through Python literals is how strings got rewritten)
    try:
        json.loads(clean_text)
        return clean_text
    except (ValueError, TypeError):
        pass
    try:
        py_compatible_text = _json_literals_to_python(clean_text)
        parsed = ast.literal_eval(py_compatible_text)
        if isinstance(parsed, (dict, list)):
            return json.dumps(parsed)
    except Exception as e:
        # Not a fault: this branch runs for every reply that is prose + JSON (nearly all of them),
        # and in native mode for every machine-written action — 17 lines a round of nothing
        # (ONODE-26, 6 Nov 2026). The JSON path below is the normal one; keep the detail at DEBUG.
        logging.getLogger("Parser").debug(f"[Sanitize] not a Python literal ({e}); using the JSON path")

    # 4. Fallback: Regex Fix — only OUTSIDE an object that already reads as JSON.
    return _fix_quotes_outside_json(clean_text)


def _fix_quotes_outside_json(text: str) -> str:
    """The single-quote → double-quote repair for a Python-style dict, applied only to the text
    BETWEEN the objects that already decode as JSON; those are returned byte for byte.

    The repair ran over the whole reply whenever prose (or a tool-call wrapper) stood around the
    action — nearly always — and it reads `', '` and `':'` as dict punctuation wherever they sit.
    Inside a valid action they sit in SQL: Ares on ONODE-29 (8 Nov 2026) sent
        … WHERE plate IN ('W{{run}}', 'V{{run}}') …
    which left here as `('W{{run}}" , 'V{{run}}')` — a broken string, "no action JSON" — and a
    finding he had confirmed three times was refused four times, then lost with the round
    ("the tool calls are being dropped by the harness"). Valid JSON is never repaired."""
    decoder = json.JSONDecoder()
    out, pos, gap_from = [], 0, 0

    def repaired(gap: str) -> str:
        gap = re.sub(r"(?<=[\{\[\,\:])\s*'(?![s\w])", ' "', gap)
        return re.sub(r"(?<![s\w])'\s*(?=[\}\]\,\:])", '" ', gap)

    while True:
        at = text.find("{", pos)
        if at == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, at)
        except ValueError:
            pos = at + 1
            continue
        if not isinstance(obj, dict) or not obj:
            pos = at + 1
            continue
        out.append(repaired(text[gap_from:at]))
        out.append(text[at:end])
        pos = gap_from = end
    out.append(repaired(text[gap_from:]))
    return "".join(out)


def extract_all_jsons(text: str) -> List[Dict[str, Any]]:
    """
    Robust JSON extractor — scans text for all JSON objects that contain an 'action' key.
    Falls back to ast.literal_eval for Python-style dict strings.
    """
    # The agent loops scan the raw reply with THIS function, not through sanitize_json_input,
    # so the DSML translation has to happen here too or a tool call still reads as prose.
    if "DSML" in text:
        text = _dsml_to_action_json(text)
    if "<tool_name>" in text or "<action>" in text:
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
                    clean = _json_literals_to_python(match)
                    obj = ast.literal_eval(clean)
                    if isinstance(obj, dict) and "action" in obj:
                        results.append(obj)
                except Exception:
                    continue
        except Exception:
            pass

    # The model dropped the LAST closing brace(s) of the action (Prometheus on ONODE-23, 9 Nov 2026:
    # three identical revise_design_contract replies ending "...ACTIVE"}}}}}" — five closers for six
    # openers — and the round ended "no action JSON"). Close at most two, only when the text ends on
    # a closer outside any string: a reply cut mid-value (the output cap) is never "repaired".
    if not results:
        fixed = _close_unbalanced(text)
        if fixed is not None:
            results.append(fixed)

    # LAST RESORT: the model described the call in markdown instead of emitting JSON. Only reached
    # when every parser above found nothing, so a well-formed action always wins over this.
    if not results:
        md = _markdown_action_to_action_json(text)
        if md:
            results.append(md)

    return results



def _close_unbalanced(text: str, max_missing: int = 2):
    """The action object whose only defect is up to `max_missing` missing closers at its END."""
    m = re.search(r'\{\s*"action"\s*:', text)
    if not m:
        return None
    body = text[m.start():].rstrip().rstrip("`").rstrip()
    stack, in_str, esc = [], False, False
    for ch in body:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or stack.pop() != ch:
                return None
    if in_str or not stack or len(stack) > max_missing or not body or body[-1] not in "}]":
        return None
    try:
        obj = json.loads(body + "".join(reversed(stack)))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and "action" in obj else None


def _norm_for_compare(text: str) -> str:
    """ข้อความสำหรับเทียบซ้ำ — ตัดช่องว่าง/ตัวพิมพ์ออก เหลือแก่นที่โมเดลพูดจริง"""
    return " ".join((text or "").split()).lower()


def repeats_previous(content: str, previous: str, min_chars: int = 200,
                     overlap_ratio: float = 0.85) -> bool:
    """True เมื่อคำตอบเทิร์นนี้ 'เหมือนเดิม' กับเทิร์นก่อน — repetition ข้ามเทิร์น

    ต่างจาก is_degenerate_repetition ที่ดูภายในคำตอบเดียว: เคสนี้แต่ละคำตอบดูปกติดี แต่เป็น
    คำตอบเดิมซ้ำ ๆ (SCRUM-37 รอบ 5-6: deepseek-reasoner พิมพ์ย่อหน้าวิเคราะห์ StaticPool เดิม
    เป๊ะสามเทิร์นติดจนโดนตัดรอบ). ทำไมมันวน: ไม่มี action = ไม่มี tool result ใหม่เข้า history
    และ hint ที่ส่งกลับก็ข้อความเดิม ⇒ input เทิร์นหน้าแทบเท่าเดิม โมเดลจึงตอบเดิม — วงจรปิด
    ที่ต้องมีใครสักคนหักออก. คืน True แล้วให้ caller เปลี่ยน 'ของที่ส่งเข้าไป' ไม่ใช่ย้ำกฎเดิม.
    """
    a, b = _norm_for_compare(content), _norm_for_compare(previous)
    if len(a) < min_chars or len(b) < min_chars:
        return False
    if a == b:
        return True
    # เทียบด้วยประโยคยาว: ซ้ำเกิน overlap_ratio ของฝั่งที่สั้นกว่า = คำตอบเดิม
    def _sentences(t):
        return {s.strip() for s in re.split(r"[.!?\n]+", t) if len(s.strip()) >= 60}
    sa, sb = _sentences(a), _sentences(b)
    if not sa or not sb:
        return False
    return len(sa & sb) / min(len(sa), len(sb)) >= overlap_ratio


def is_degenerate_repetition(content: str, min_repeats: int = 3) -> bool:
    """True when a reply is the same long sentence over and over.

    A model that hits a wall it believes is impassable does not stop — it paraphrases its own
    dead end until the output budget is gone, and the step ends with no action. Both agents that
    have done this were RIGHT about the wall (Hephaestus could not express a deletion; Artemis
    had found a CSV that asked for something the app truthfully does not do) and neither had
    anywhere to put the finding. Detecting the shape is what lets the caller answer the actual
    obstacle instead of repeating the format rule.

    Lives in core because it is agent-independent: it was written for Hephaestus, and Artemis hit
    the identical failure two hours later against a private copy that did not exist.
    """
    counts = {}
    for line in content.splitlines():
        line = line.strip()
        if len(line) < 60:          # short lines repeat legitimately in code and tables
            continue
        counts[line] = counts.get(line, 0) + 1
        if counts[line] >= min_repeats:
            return True
    return False


# ──────────────────────────────────────────────────────────────────────────────────────────────
# WHY a reply held no action — said to the model, so its next reply is not the same one
# ──────────────────────────────────────────────────────────────────────────────────────────────
# "No action JSON found. Call exactly one tool" was the whole answer for every kind of unreadable
# reply, and the model's next reply was the same reply: 8 of Ares's 28 recorded rounds ended
# "Stalled: 3 turns with no action JSON" (ONODE-58, 16 Nov 2026: one probe, then the same call
# three times with its `invoke name=…` line missing). Three different things were wrong in those
# rounds and each has a different way out; the reply itself says which.
NATIVE_UNREADABLE = "[tool call not readable:"          # written by core/llm_langchain._chat_native
_LONG_RUN = re.compile(r"(.)\1{199,}", re.DOTALL)
_DSML_NAMED = re.compile(r'invoke\s+name="(?!args"|action")[^"]+"')

JSON_FORM = '{"action": "<tool name>", "args": {…}}'
_FOLD_RUN = re.compile(r"(.)\1{79,}", re.DOTALL)


def shown_unreadable(content: str) -> str:
    """An unreadable reply as it is kept in the history: every run of one character folded to its
    first eight and its length. The model writes its next reply from the history; a 24,000-character
    run kept three times over is 72,000 characters of the very thing that broke the reply."""
    return _FOLD_RUN.sub(lambda m: f"{m.group(1) * 8}…[{m.group(1)!r} × {len(m.group(0))}]", str(content or ""))


_TYPED_RUN = re.compile(r"(.)\1{39,}", re.DOTALL)


def cut_in_a_block(content: str) -> bool:
    """An odd number of ``` fences = a block that never closed = a reply cut at the output cap."""
    return str(content or "").count("```") % 2 == 1


def typed_long_value(content: str):
    """(char, run length) of the longest run of one character (40+) in a reply, else None. A reply
    cut at the output cap inside such a run was TYPING a long value out (ONODE-72: a 201-character
    `reason` became 8192 tokens of 'ก', twelve times)."""
    runs = [(m.group(1), len(m.group(0))) for m in _TYPED_RUN.finditer(str(content or ""))]
    return max(runs, key=lambda r: r[1]) if runs else None


def why_no_action(content: str, long_value_hint: str = "") -> str:
    """What to tell a model whose reply held no readable action. Never empty.

    `long_value_hint` = how THIS agent sends a long value without typing it (Ares:
    `{{repeat:A:5000}}`); without one the advice is to shorten the value."""
    text = str(content or "")
    tail = f" Reply with ONE action in this exact form and nothing after it: {JSON_FORM}"
    run = _LONG_RUN.search(text)
    if run:
        return (f"Your reply was CUT at the output limit before the action closed: it held one character "
                f"({run.group(1)!r}) typed {len(run.group(0))}+ times in a row, so nothing ran. Do not "
                f"type a long value out. " + (long_value_hint or "Send a much shorter value.") + tail)
    if NATIVE_UNREADABLE in text:
        return ("Your tool call arrived with arguments that are not valid JSON (often a reply cut at the "
                "output limit). Nothing ran. Send the call again, shorter"
                + (f" — {long_value_hint}" if long_value_hint else "") + "." + tail)
    if "DSML" in text or "<invoke" in text or "<parameter" in text:
        if not _DSML_NAMED.search(text):
            return ("Your reply had tool-call markup with arguments but NO tool name — the "
                    "`invoke name=\"…\"` line was missing, so nothing ran and I cannot tell which tool "
                    "you meant. Do not use that markup at all." + tail)
        if not re.search(r"</[^<>]*calls>\s*$", text.strip()):
            return ("Your tool-call markup was not finished (no closing `calls` tag) — the reply was "
                    "probably cut at the output limit, so nothing ran. Send a shorter call, not in that "
                    "markup." + tail)
        return ("Your tool-call markup could not be read, so nothing ran. Do not use that markup." + tail)
    if '"action"' in text or "'action'" in text:
        return ("Your reply had an action but it is not valid JSON (an unescaped quote or newline inside "
                "a string, or a brace that never closes), so nothing ran." + tail)
    return ("No action found in your reply — text alone does nothing. Call exactly one tool, or finish "
            'with {"action": "task_complete", "args": {"summary": "..."}}.')
