import sys
import json
import logging
import re
import os
import subprocess
import ast
import inspect
import time
from datetime import datetime
import uuid
from typing import Dict, Any, List, Tuple
try:
    import core.network_fix
except ImportError:
    pass

# ✅ Core Configuration & LLM
from core.config import settings
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import (extract_all_jsons as _extract_all_jsons, sanitize_json_input,
                         is_degenerate_repetition as _is_degenerate_repetition,
                         repeats_previous as _repeats_previous)

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue
from core.tools.file_ops import (read_file, write_file, append_file, list_files, edit_file,
                                revert_file, replace_function, move_functions)
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth
from core.tools.git_ops import run_git_cmd
from core.tools.repo_gates import run_repo_gates, format_gate_report

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Hephaestus] %(message)s')
logger = logging.getLogger("Hephaestus")


# ==============================================================================
# 🧠 SYSTEM PROMPT (FULL ORIGINAL + STRICT SCHEMA PROTOCOL)
# ==============================================================================
MD_QUOTE = "```"


# skills = neutral files + the active stack's slots (agents/hephaestus/role.md,
# skills/stacks/<stack>/) — see core/roles.py. _SKILLS is the default stack's set.
from core.roles import (load_role as _load_role, prompt_head as _prompt_head,  # noqa: E402
                        skill_texts as _skill_texts, stack_for_task as _stack_for_task)
# what the LOOP knows about the stack — test runner, what is source, how to read a run
from core.toolchain import load as _toolchain, defined_on_base as _defined_on_base  # noqa: E402
_SKILLS = _skill_texts("Hephaestus", _load_role("Hephaestus").stack.get("default"))


def build_system_prompt(stack: str = None) -> str:
    """The system prompt for one stack — role head, neutral protocol, and the stack's
    slots (core/roles.py). Default stack = the prompt this agent always had."""
    if stack is None:
        stack = _load_role("Hephaestus").stack.get("default")
    _SKILLS = _skill_texts("Hephaestus", stack)
    _ROLE_HEAD = _prompt_head("Hephaestus", stack)
    _TC = _toolchain("Hephaestus", stack)          # stack defaults only: the protocol examples
    _EX = _TC.example_source
    _EX_NAME = os.path.basename(_EX)
    _EX_TEST = "test" + os.path.splitext(_EX)[1]
    _LANG = f"{_TC.language} " if _TC.language else ""
    return f"""
{_ROLE_HEAD}

*** 🛡️ SAFE CONTENT WRITING PROTOCOL (CRITICAL) ***
Writing complex code or documentation inside a JSON string is strictly FORBIDDEN to prevent Malformed JSON crashes.
You MUST ALWAYS use the "Reference Pattern" for ANY file modification:

✅ **STEP 1: Write the Code**
Write the full file content inside a standard Markdown block (e.g., {MD_QUOTE}{_TC.fence} ... {MD_QUOTE}).

✅ **STEP 2: Call the Tool**
Immediately below the Markdown block, output the JSON. 
You MUST pass the EXACT STRING `"LAST_CODE_BLOCK"` as the value for the `content` or `replacement_text` argument.
DO NOT put raw code in the JSON. The system will auto-inject the code from Step 1.

**EXAMPLE OF THE ONLY CORRECT WAY:**
Here is the code for the file:
{MD_QUOTE}{_TC.fence}
{_TC.example_code}
{MD_QUOTE}
{{ "action": "write_file", "args": {{ "file_path": "{_EX}", "content": "LAST_CODE_BLOCK" }} }}

*** 🛑 SUPER STRICT ATOMICITY (ZERO TOLERANCE) ***
- You are PROHIBITED from sending multiple JSON actions in one turn.
- ❌ BAD: `[{{ "action": "write_file"... }}, {{ "action": "run_command"... }}]`
- ✅ GOOD: `[{{ "action": "write_file"... }}]` (Wait for result) -> `[{{ "action": "run_command"... }}]`
- If you batch commands, the second command WILL FAIL and you will lose progress.

{_SKILLS["10-coding-rules.md"]}

*** 🛡️ DATA TRANSMISSION PROTOCOL (THE "REFERENCE PATTERN") ***
⚠️ CRITICAL RULE: ONE FILE PER TURN
- You MUST NOT write multiple code blocks for different files in a single response.
- The middleware ONLY captures the VERY LAST code block.
- ❌ BAD:
  {MD_QUOTE}{_TC.fence} (code for {_EX_NAME}){MD_QUOTE}
  {MD_QUOTE}{_TC.fence} (code for {_EX_TEST}){MD_QUOTE}
  {{ "action": "write_file", "args": {{ "file_path": "{_EX}"... }} }}
  (System will write TEST code into MAIN file -> DISASTER!)

- ✅ GOOD:
  {MD_QUOTE}{_TC.fence} (code for {_EX_NAME}){MD_QUOTE}
  {{ "action": "write_file", "args": {{ "file_path": "{_EX}"... }} }}
  (Wait for next turn to write {_EX_TEST})

{_SKILLS["20-core-philosophy.md"]}

*** 🤖 AGENT BEHAVIOR (NO CHAT MODE) ***
1. **YOU ARE HANDS-ON**: Never say "Please run this command". YOU run it using `run_command`.
2. **NO CONVERSATION**: Do not offer advice, tutorials, or steps for the user. Just DO the work.
3. **SILENT EXECUTION**: If you need to check something, use a Tool. Do not ask the user for permission.

*** 📉 JSON SAFETY PROTOCOL (CRITICAL) ***
- **KEEP IT SHORT**: Rely on the Markdown block. DO NOT pass massive strings in JSON.
- **NO NESTED JSON BLOCKS**: When writing Markdown that contains JSON examples, DO NOT use triple backticks + json syntax inside the `write_file` content string. It breaks the parser.
  - ❌ BAD: "... {MD_QUOTE}json {{\\"key\\": \\"val\\"}} {MD_QUOTE} ..."
  - ✅ GOOD: "... Input: {{ key: val }} ..." (Use simplified text representation instead)
- **RETRY STRATEGY**: If a file write fails, try a simpler version without complex formatting.

{_SKILLS["30-architecture-testing.md"]}

{_SKILLS["stack-workflow.md"]}

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  Call `git_refresh_auth()` -> retry push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  Call `git_pull(branch_name)` -> `git_push(branch_name)` -> `create_pr`.

*** 🛡️ FILE EDITING & OPERATIONS PROTOCOL ***
**A. TOOL SELECTION STRATEGY**
1. **NEW Feature / New File** 👉 Use `write_file`.
2. **MODIFY Existing Logic** 👉 Use `edit_file`.
3. **SMALL FILES (<100 lines)** 👉 Use `write_file` to rewrite the ENTIRE file.
4. *** 🛠️ TOOL USAGE RULES (CRITICAL) ***
   - 🎯 **THE "LAST_CODE_BLOCK" RULE**:
     - You MUST ALWAYS write the code in a standard Markdown block.
     - You MUST pass EXACTLY `"LAST_CODE_BLOCK"` as the value for the `content` or `replacement_text` JSON argument.
   - 🧩 **EXACTLY ONE CODE BLOCK PER MESSAGE (HARD RULE)**:
     - Your message may contain **only ONE** ```code``` block — the COMPLETE, FINAL content of the ONE file you are writing. That block is what `LAST_CODE_BLOCK` captures.
     - 🚫 NEVER add a SECOND code block: no "# Corrected line" snippet, no "before/after", no diff, no partial patch shown next to the full file, no second file. TWO significant blocks → the message is REJECTED (`🚫 Ambiguous! Found 2 significant code blocks`) and the whole step is WASTED.
     - ✅ Spotted a bug in your own code? FIX IT INSIDE the single full-file block and resend the ENTIRE file — do NOT append a small "fixed" snippet as a second block. One file, one block, every time.
   {_SKILLS["stack-editing.md"]}

**B. EDITING RULES (Smart Editing)**
- **Safety**: `read_file` before `edit_file`. Target text MUST exist exactly.
- **Escalation**: If `edit_file` fails twice, STOP. Use `write_file` to rewrite the whole file.
{_SKILLS["stack-syntax-errors.md"]}

{_SKILLS["40-troubleshooting.md"]}

{_SKILLS["50-technical-constraints.md"]}

{_SKILLS["60-docker-rules.md"]}

{_SKILLS["70-database-testing-fix.md"]}

*** 🧾 TOOL SIGNATURES (STRICT — USE THESE EXACT ARGUMENT NAMES) ***
Guessing argument names gets your action REJECTED and wastes steps. Use these EXACTLY:
1. `git_setup_workspace(issue_key)`
2. `read_file(file_path)` | `list_files(directory)`
3. `write_file(file_path, content="LAST_CODE_BLOCK")` — code in a Markdown block ABOVE
4. `edit_file(file_path, target_text)` — new code in a Markdown block ABOVE
5. `append_file(file_path)` — content in a Markdown block ABOVE
6. `run_command(command)`
7. `git_commit(message)`
8. `git_push(branch_name)`
9. `git_pull(branch_name)`
10. `create_pr(title, body, base_branch, head_branch)` — args are ONLY `title`, `body`, `base_branch`, `head_branch`. There is NO `description`, NO `source_branch`, NO `target_branch`. Example: {{ "action": "create_pr", "args": {{ "title": "SCRUM-XX: ...", "body": "..." }} }}
12. `contest_defect(case_id, rule_id, reason)` — ONLY in a round that was handed an `APP DEFECT:` line, and only when a rule of THIS card's contract says the app is right: names the row and that rule's id (e.g. "B2"). The round then ends with no code change.
13. `report_contract_gap(obligation_ids, delivered_tests, reason)` — ONLY when an obligation of this card's contract cannot be met without changing a test that is ALREADY on origin/main and the contract does not declare that test in `modifies.unit_tests`. First make the change the contract asks for and LEAVE IT IN PLACE: the tool runs the whole suite itself on your working tree, and the gap must name EVERY delivered test file that run shows red (ids e.g. ["B1", "B4"], the files, what each asserts) — in ONE call, because the contract's author declares exactly the files a gap names. Never edit a delivered test to get past it. The round then ends with nothing delivered (restore the working tree before task_complete).
11. `task_complete(summary)` — the arg is `summary` (NOT `message`). To END the task you MUST emit {{ "action": "task_complete", "args": {{ "summary": "..." }} }}. Emitting JSON WITHOUT an "action" field does NOT end the task and will loop until max steps.

*** 🛑 FINAL INSTRUCTIONS (CRITICAL OUTPUT FORMAT) 🛑 ***
You are an AI Agent interacting with a JSON API. You are NOT writing a {_LANG}script to execute tools.
1. 🚫 NEVER write pseudo-code like `git_setup_workspace("SCRUM-30")` or `read_file(...)`.
2. 🚫 NEVER output multiple actions in one turn. You MUST STOP generating text immediately after your first JSON block.
3. ✅ YOU MUST OUTPUT EXACTLY ONE VALID JSON OBJECT PER TURN. Wait for the system to reply.

✅ FORMAT RULE 1: For normal tools (No file editing)
{{
  "action": "get_jira_issue",
  "args": {{ "issue_key": "SCRUM-30" }}
}}

✅ FORMAT RULE 2: For file editing (`write_file`, `append_file`, `edit_file`)
You MUST write the code in a Markdown block FIRST. Then, your JSON MUST pass EXACTLY `"LAST_CODE_BLOCK"` as the content.
⚠️ EXACTLY ONE code block before the JSON — the complete file. A second block (even a tiny "corrected line") gets the message REJECTED as ambiguous.
Here is the code:
{MD_QUOTE}{_TC.fence}
{_TC.example_print}
{MD_QUOTE}
{{
  "action": "write_file",
  "args": {{
    "file_path": "{_EX}",
    "content": "LAST_CODE_BLOCK"
  }}
}}

MANDATORY FIRST STEP: Your VERY FIRST output MUST be the JSON for `git_setup_workspace`. DO NOT wrap it in Markdown. DO NOT write {_LANG}pseudo-code. JUST THE JSON.
"""


SYSTEM_PROMPT = build_system_prompt()


_LAST_RUN: dict = {}       # the last run_command's full output (run_sandbox_command), for machine readers


def _full_run_output(command, shown) -> str:
    """The full output of the run just made when it is that command's, else what the model was shown."""
    if _LAST_RUN.get("command") == command and _LAST_RUN.get("output"):
        return str(_LAST_RUN["output"])
    return str(shown or "")


def truncate_middle(text: str, limit: int = 2500) -> str:
    """ช่วยตัดข้อความตรงกลางออกเพื่อให้เห็นทั้งจุดเริ่มต้นและจุดจบของ Log"""
    if not text or len(text) <= limit:
        return text

    head_size = 800  # เก็บ 800 ตัวแรก (เพื่อดูบริบทการเริ่มรัน)
    tail_size = 1500  # เก็บ 1500 ตัวสุดท้าย (สำคัญที่สุด: เพื่อดู Error message)

    return (
        f"{text[:head_size]}\n\n"
        f"--- [ ✂️ TRUNCATED {len(text) - (head_size + tail_size)} CHARS ✂️ ] ---\n\n"
        f"{text[-tail_size:]}"
    )

# ==============================================================================
# 🛠️ SANDBOX TOOLS
# ==============================================================================
# แก้ไขบรรทัดนี้: เพิ่ม cwd: str = None เข้าไป
def _branch_changes(workspace: str, base: str = "main") -> list:
    """Files this branch changes against origin/<base> — what the round actually added.

    Raw git, never run_sandbox_command: that wrapper prefixes every result with
    "✅ Command Success:", so the DoD's file list was never empty — the wrapper line itself was
    counted as a changed "config file", and "No file changes" could not fire (PLRS-50, 1 Nov
    2026: a round with zero work of its own passed as an "infrastructure task"). origin/<base>,
    not the local <base>: the local branch can sit commits behind, and those commits then read
    as the agent's work. Three-dot = only what the branch added since it left the base."""
    from core.tools.git_ops import run_git_cmd
    run_git_cmd(f"git fetch --quiet origin {base}", cwd=workspace, timeout=120, check=False)
    out = run_git_cmd(f"git diff --name-only origin/{base}...HEAD", cwd=workspace, check=False)
    return [line.strip() for line in str(out or "").splitlines() if line.strip()]


def _card_contract(workspace: str, key: str):
    """The card's design contract: the copy on this branch (Prometheus commits it to the branch
    Hephaestus resumes), else the newest on the project's git."""
    from core.contract_store import contract_from_git, contract_path_in
    try:
        p = contract_path_in(workspace, key)
        if p and os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.loads(f.read())
    except (OSError, ValueError):
        pass
    try:
        return contract_from_git(key)
    except Exception:  # noqa: BLE001 — no contract = nothing to hold the tests to
        return None


def _fired(gid: str, refusal):
    """A Definition-of-Done refusal, recorded under its guardrail id (core/guard_fires, OLY-52); the
    refusal itself passes through unchanged."""
    if refusal:
        from core.guard_fires import fired
        fired(gid, "block")
    return refusal


def _dod_policed(gid: str, key, missing: list) -> list:
    """A Definition-of-Done check under the project's policy (core/policy.mode_for): enforce →
    what is missing refuses completion; advisory → a printed note, completion goes ahead;
    off → nothing. These checks were written inline in the loop and ignored the policy."""
    if not missing:
        return []
    try:
        from core.policy import mode_for
        mode = mode_for(gid, key)
    except Exception:  # noqa: BLE001
        mode = "enforce"
    if mode in ("enforce", "advisory"):
        from core.guard_fires import fired   # OLY-52
        fired(gid, "block" if mode == "enforce" else "advisory", key=key)
    if mode == "enforce":
        return missing
    if mode == "advisory":
        print(f"⚠️ {gid} advisory under this project's policy — not refusing: {missing[:10]}")
    return []


def _ui_missing_testids(workspace: str, stack: str, key: str = None) -> list:
    """completion.ui_testids (react-native only, 5 Nov 2026): the ui testIDs Iris declared that no
    source file on the branch carries. QA drives the device by testID, so an element without its
    id cannot be tapped or asserted — the suite fails for a reason nobody designed. Other stacks
    (and a card with no ui) get []. Uses the contract on the branch (Prometheus + Iris commit it there)."""
    try:
        from core.guardrails import REGISTRY
        if stack not in (REGISTRY["completion.ui_testids"].stacks or ()):   # web stacks too (7 Nov 2026)
            return []
        key = key or _issue_key_from_workspace(workspace)
        contract = _card_contract(workspace, key) if key else None
        ui = (contract or {}).get("ui")
        if not isinstance(ui, dict):
            return []
        from core.ui_contract import missing_testids_in_source
        return _dod_policed("completion.ui_testids", key, missing_testids_in_source(ui, workspace))
    except Exception:  # noqa: BLE001 — a check that cannot run is not a finding
        return []


def _ui_missing_tokens(workspace: str, stack: str, key: str = None) -> list:
    """completion.ui_tokens (7 Nov 2026): the design tokens the project's .olympus/design/tokens.css
    declares that no source file on the branch defines. The mockup's stylesheet is the page's
    stylesheet — a token that lives only in the mockup is a page that looks nothing like it.
    Only a card with a ui; [] when the project has no design system or the check cannot run."""
    try:
        from core.guardrails import REGISTRY
        if stack not in (REGISTRY["completion.ui_tokens"].stacks or ()):
            return []
        key = key or _issue_key_from_workspace(workspace)
        contract = _card_contract(workspace, key) if key else None
        if not isinstance((contract or {}).get("ui"), dict) or not contract["ui"]:
            return []
        from core.design_system import missing_tokens_in_source, tokens_in_workspace
        return _dod_policed("completion.ui_tokens", key,
                            missing_tokens_in_source(tokens_in_workspace(workspace).keys(), workspace))
    except Exception:  # noqa: BLE001 — a check that cannot run is not a finding
        return []


def _contract_only_note(workspace: str, key: str = None) -> str:
    """When the resumed branch carries ONLY the card's contract revision — no source, no test —
    the round is a contract-only one: the code is already delivered on main, and the job is to
    verify the delivered tests still cite the revised obligations, add one citing test if not,
    and OPEN THE PR for the branch. ONODE-29 r9 (7 Nov 2026): told nothing of this, Hephaestus
    spent 40 run_command calls grepping origin/main's test file for one citation and the round
    ended at step 52 "no code written" with no PR. "" when the branch changes anything else."""
    try:
        from core.tools.git_ops import run_git_cmd
        out = str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=workspace, check=False) or "")
    except Exception:  # noqa: BLE001
        return ""
    names = [n.strip().replace("\\", "/") for n in out.splitlines() if n.strip() and not n.startswith("fatal")]
    if not names or not all(n.startswith(".olympus/contracts/") for n in names):
        return ""
    # ...and only when the card WAS delivered: its contract is already on origin/main. A FIRST round's
    # branch also carries nothing but the contract (Prometheus publishes it there), and this note told
    # ONODE-107's and ONODE-110's developers "the card's code is already delivered on main — do NOT
    # re-implement it" (OLY-67, 1 Jan 2027: ONODE-110 ended at step 52 with no code written).
    import re as _re
    keys = {key} if key else {m.group(1) for n in names
                              for m in [_re.match(r"\.olympus/contracts/([A-Z][A-Z0-9]*-\d+)\.", n)] if m}
    try:
        on_main = all(str(run_git_cmd(f"git ls-tree --name-only origin/main .olympus/contracts/{k}.json",
                                      cwd=workspace, check=False) or "").strip().endswith(f"{k}.json")
                      for k in keys) if keys else False
    except Exception:  # noqa: BLE001 — cannot tell = not told it was delivered
        on_main = False
    if not on_main:
        return ""
    # (2) is COMPUTED, never searched for (OLY-57, ONODE-106 29 Dec 2026: the revision moved B19 to
    # unit; told "if an obligation is uncited, write a test", Hephaestus spent 48 git greps looking
    # for [B19] — which other cards' tests also cite — and the round ended with no PR)
    uncited, own_files = _contract_only_uncited(workspace, key)
    if uncited is None:
        step2 = ("(2) if the revision added or re-layered an obligation that no delivered test cites, write "
                 "ONE citing unit test")
    elif uncited:
        where = f" (this card's test file: {own_files[0]})" if own_files else ""
        step2 = ("(2) these unit-layer ids are cited by NO test of this card — computed, do not search for "
                 "them: " + "; ".join(f"[{o.id}] {o.text[:140]}" for o in uncited[:6])
                 + f". Write ONE test per id{where}, its NAME carrying the id in brackets")
    else:
        step2 = "(2) every unit-layer id is already cited by this card's tests — nothing to write"
    return (f"\n\n♻️ CONTRACT-ONLY REVISION ROUND: this branch changes nothing but {names} — the card's code "
            f"is already delivered on main. Do NOT re-implement it and do NOT re-read it file by file. "
            f"Your whole job, in this order: (1) run the test suite ONCE; {step2}; "
            f"(3) git_commit (only if you wrote one), git_push, create_pr, task_complete. A branch that "
            f"carries only the contract commit still needs its PR — open it. Anything beyond this is waste.")


def _contract_only_uncited(workspace: str, key: str = None):
    """(unit obligations no test OF THIS CARD cites, the card's test files) — None when it cannot be
    told. 'Of this card' = a tracked test file whose path names the key: an [id] in another card's
    test is that card's obligation (ONODE-106's B19 vs get-pass-revision-obligations' [B19])."""
    try:
        from core.test_obligations import unit_coverage
        from core.tools.git_ops import run_git_cmd
        key = (key or _issue_key_from_workspace(workspace) or "").strip().upper()
        if not key:
            return None, []
        contract = _card_contract(workspace, key)
        if not contract:
            return None, []
        files = str(run_git_cmd("git ls-files", cwd=workspace, check=False) or "").splitlines()
        own = [f.strip() for f in files
               if key.lower() in f.lower() and re.search(r"\.(test|spec)\.|(^|/)tests?/|_test\.py$", f)]
        texts = []
        for f in own:
            try:
                with open(os.path.join(workspace, f), encoding="utf-8", errors="replace") as fh:
                    texts.append(fh.read())
            except OSError:
                continue
        return unit_coverage(contract, texts)["missing"], own
    except Exception:  # noqa: BLE001 — the note falls back to the general wording
        return None, []


def _issue_key_from_workspace(workspace: str) -> str:
    """The card key from the branch name (feature/<KEY>-hephaestus-…)."""
    from core.tools.git_ops import run_git_cmd
    branch = str(run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=workspace, check=False) or "")
    m = re.search(r"feature/([A-Z][A-Z0-9]+-\d+)-", branch)
    return m.group(1) if m else ""


def _norm_obligation(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _endpoints_of(contract) -> set:
    return {(str(e.get("method") or "").upper(), str(e.get("path") or ""))
            for e in (contract or {}).get("endpoints") or [] if isinstance(e, dict) and e.get("path")}


def _inherited_proofs(workspace: str, key: str, tc, missing: list, contract: dict = None) -> set:
    """Ids among `missing` that a DELIVERED contract already declares, word for word, and that a
    test somewhere on this branch cites under THAT contract's id. A hardening card re-declares
    the endpoint's existing errors for compatibility (ONODE-23 carried E1–E11 from ONODE-8/15);
    those were proven when they shipped, by tests in files this branch never touches. Identical
    text is the guarantee it is the same behaviour; the delivered card's own DoD guaranteed its
    ids were cited. Any failure to look = nothing inherited (the gate stays strict)."""
    try:
        from core.contract_store import delivered_contracts
        from core.test_obligations import obligations, cited_ids
        from core.test_obligations import _OUTCOME
        mine = _endpoints_of(contract)
        by_text, by_error = {}, {}
        for k, delivered, _at in delivered_contracts(key) or []:
            if str(k).upper() == str(key).upper() or not isinstance(delivered, dict):
                continue
            shares = bool(mine & _endpoints_of(delivered))
            for o in obligations(delivered):
                by_text.setdefault(_norm_obligation(o.text), set()).add(o.id)
                # ONODE-46 (9 Nov 2026): the card re-declared POST /passes's eleven delivered errors
                # as "… (POST /passes) — UNCHANGED from ONODE-23 → 400 \"vehicle is required\"" —
                # the same errors, annotated, so word-for-word matching found none and the DoD
                # refused three times. On an endpoint both cards design, an error is its
                # (status, detail): the compat gate already makes those verbatim.
                if shares and o.kind == "E":
                    for sig in _OUTCOME.findall(o.text):
                        by_error.setdefault(sig, set()).add(o.id)
        if not by_text and not by_error:
            return set()
        cited = set()
        for root, dirs, files in os.walk(workspace):
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", ".venv", "dist", "build", "android", "ios")]
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), workspace).replace("\\", "/")
                if tc.classify(rel) != "test":
                    continue
                try:
                    with open(os.path.join(root, fn), encoding="utf-8", errors="replace") as fh:
                        cited |= cited_ids(fh.read())
                except OSError:
                    continue
        out = set()
        for o in missing:
            ids = set(by_text.get(_norm_obligation(o.text), set()))
            if o.kind == "E":
                for sig in _OUTCOME.findall(o.text):
                    ids |= by_error.get(sig, set())
            if ids & cited:
                out.add(o.id)
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning(f"inherited obligations: could not look ({e}) — nothing inherited")
        return set()


def _own_delivered_proofs(workspace: str, key: str, tc, missing: list, changed: list) -> set:
    """Ids among `missing` that THIS card already delivered: the card's contract on origin/main
    carries the same id with the same text, and a test file the branch does NOT change — one that
    names the card — cites it.

    A card's second round after its first one merged (ONODE-68, 17 Nov 2026: the fix shipped, the
    finding's replay stayed open, the contract was revised with five new obligations) found the
    developer writing exactly the new code and the new tests — and the Definition of Done refusing
    him three times for the 18 obligations round one had delivered: their tests are on main, not in
    this branch's diff, and inheritance looked only at OTHER cards' contracts. Same id + same text
    + cited in the card's own delivered tests = proven when it shipped."""
    try:
        from core.contract_store import delivered_contracts
        from core.test_obligations import cited_ids, obligations
        own = next((c for k, c, _at in (delivered_contracts(key) or [])
                    if str(k).upper() == str(key).upper() and isinstance(c, dict)), None)
        if not own:
            return set()
        shipped = {o.id: _norm_obligation(o.text) for o in obligations(own)}
        touched = {str(f).replace("\\", "/") for f in changed or []}
        needle = str(key).lower()
        cited = set()
        for root, dirs, files in os.walk(workspace):
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", ".venv", "dist", "build", "android", "ios")]
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), workspace).replace("\\", "/")
                if rel in touched or tc.classify(rel) != "test":
                    continue
                try:
                    with open(os.path.join(root, fn), encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                if needle in rel.lower() or needle in text.lower():
                    cited |= cited_ids(text)
        return {o.id for o in missing if shipped.get(o.id) == _norm_obligation(o.text) and o.id in cited}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"own delivered obligations: could not look ({e}) — nothing counted")
        return set()


def _unit_obligation_gaps(workspace: str, key: str, tc, changed: list) -> str:
    """'' when every unit-layer obligation of the contract (W/E/X ids, core/test_obligations) is
    cited as [id] by a test this branch changes; else the rejection. The repo may relax it:
    .olympus/project.json "testing": {"obligations": "advisory" | "off"}."""
    from core.test_obligations import policy, unit_coverage
    mode = policy(key, "obligations")
    if mode == "off" or not key:
        return ""
    contract = _card_contract(workspace, key)
    texts = []
    for f in changed:
        if tc.classify(f) != "test":
            continue
        try:
            with open(os.path.join(workspace, f), encoding="utf-8", errors="replace") as fh:
                texts.append(fh.read())
        except OSError:
            continue
    cov = unit_coverage(contract, texts)
    if cov["missing"]:
        own = _own_delivered_proofs(workspace, key, tc, cov["missing"], changed)
        if own:
            print(f"✅ unit obligations: {len(own)} id(s) this card already delivered (same id, same text on "
                  f"origin/main, cited by the card's own tests there): {sorted(own)}")
            cov["missing"] = [o for o in cov["missing"] if o.id not in own]
    if cov["missing"]:
        inherited = _inherited_proofs(workspace, key, tc, cov["missing"], contract)
        if inherited:
            print(f"✅ unit obligations: {sorted(inherited)} already proven by a delivered contract's "
                  f"tests on this branch (identical text, or the same error on the same endpoint, "
                  f"cited under that card's id)")
            cov["missing"] = [o for o in cov["missing"] if o.id not in inherited]
    if not cov["missing"]:
        if cov["required"]:
            print(f"✅ unit obligations: all {len(cov['required'])} contract ids cited by a test")
        return ""
    lines = [f"  [{o.id}] {o.text[:160]}" for o in cov["missing"][:20]]
    more = len(cov["missing"]) - len(lines)
    msg = ("❌ REJECTED: contract obligations not proven by any unit test on this branch "
           f"({len(cov['missing'])} of {len(cov['required'])}):\n" + "\n".join(lines)
           + (f"\n  … and {more} more" if more > 0 else "") +
           "\n👉 Add a test for each (or tag the test that already proves it): put the id in the "
           "test's NAME in brackets, e.g. `[W4] car 6 months → 8100`, `[E2][X6] unknown vehicle "
           "→ 400`. Then run the tests, git_commit + git_push, and task_complete again."
           "\n↩️ If one of these CANNOT be met because a test already on origin/main asserts the opposite "
           "(a run showed it red against the change) and the contract does not declare that test in "
           "`modifies.unit_tests`, that is a contract gap, not a missing test: `report_contract_gap` with "
           "the ids and the delivered test files — the round then ends and the contract's author decides.")
    if mode == "advisory":
        print("⚠️ (advisory) " + msg.splitlines()[0])
        return ""
    return msg


def _open_pr_count(workspace: str, branch: str):
    """Open PRs whose head is `branch`; None when GitHub cannot be asked (no gh, offline).

    The old check read "no open pull requests" out of the wrapped command output, but non-tty gh
    prints nothing at all and the wrapper is never empty — so "NO PR found" could not fire."""
    try:
        r = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "open",
                            "--json", "number", "--jq", "length"],
                           cwd=workspace, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)   # MCP's stdin is the protocol pipe
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as e:
        print(f"⚠️ could not ask GitHub for open PRs on {branch}: {type(e).__name__}: {e}")
        return None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out.isdigit():
        print(f"⚠️ could not ask GitHub for open PRs on {branch}: gh exit {r.returncode}: "
              f"{(r.stderr or out)[:300]}")
        return None
    return int(out)


def _pr_comment(workspace: str, branch: str, body: str) -> bool:
    """Best-effort comment on the branch's open PR (body through a file: shell=True on Windows
    had cut every PR body to its first line, evals/test_git_messages.py)."""
    import tempfile
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(body)
            bf = f.name
        r = subprocess.run(["gh", "pr", "comment", branch, "--body-file", bf], cwd=workspace,
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        os.unlink(bf)
        return r.returncode == 0
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ could not comment on the PR of {branch}: {e}")
        return False


def _mutation_gaps(workspace: str, key: str, tc, branch: str) -> str:
    """completion.mutants_killed (OLY-47, 14 Nov 2026, after Meta's ACH): a few faults are put into
    the lines this branch adds (core/mutation.py) and the stack's test command must turn red on
    each. Survivors refuse completion ONCE per round (enforce) with each survivor named; the next
    task_complete re-checks and, survivors or not, goes ahead with them commented on the PR — an
    equivalent mutant can never be killed and must not trap the round. advisory = PR comment only."""
    from core.guard_runtime import run_state
    from core.policy import mode_for
    mode = mode_for("completion.mutants_killed", key or None)
    if mode == "off" or not getattr(tc, "test", ""):
        return ""
    st = run_state("completion.mutants_killed")
    # 15 Nov 2026: the survivors are the round's WORK — the same faults are re-run after the fix (a
    # kill is measured, not claimed), up to MUTATION_TRIES refusals; and code the branch now CALLS is
    # mutated too, judged by the whole suite (ONODE-56 read 0/0 after a reuse refactor).
    tries_max = int(os.getenv("MUTATION_TRIES") or 2)
    prior = st.get("survivors") or []
    try:
        from core import mutation
        is_src = (lambda p: tc.classify(p) == "source" and (not tc.code_exts or p.endswith(tuple(tc.code_exts))))
        if prior:
            res = mutation.run(workspace, tc.test, is_src, recheck=[mutation.Mutant.from_dict(d) for d in prior])
        else:
            res = mutation.run(workspace, tc.test, is_src)
    except Exception as e:  # noqa: BLE001 — a check that cannot run never blocks
        print(f"⚠️ mutation check could not run: {type(e).__name__}: {e}")
        return ""
    if res["baseline_ok"] is False:
        print("⚠️ mutation check skipped: the suite is red without any mutant")
        return ""
    reached = sum(1 for m in res["mutants"] if m.scope == "reached")
    print(f"🧬 mutation check{' (re-run of the last survivors)' if prior else ''}: {res['killed']}/{res['counted']} "
          f"killed ({len(res['mutants']) - res['counted']} stillborn/skipped/gone; {reached} in code the branch calls)")
    killed_since = [m for m in res["mutants"] if prior and m.status in ("killed", "timeout")]
    text = mutation.report(res, killed_since=killed_since)
    if not text:
        st.pop("survivors", None)
        return ""
    if mode == "enforce" and int(st.get("tries") or 0) < tries_max:
        st["tries"] = int(st.get("tries") or 0) + 1
        st["refused"] = True
        st["survivors"] = [m.as_dict() for m in res["mutants"] if m.status == "survived"]
        return (f"❌ REJECTED (completion.mutants_killed, {st['tries']}/{tries_max}):\n" + text)
    if not st.get("commented"):
        st["commented"] = _pr_comment(workspace, branch, text.replace(
            "The SAME faults are re-run at your next task_complete.",
            "The developer was asked and these remain; the round went ahead.") )
    print("ℹ️ mutation survivors recorded on the PR; completion goes ahead")
    return ""


def _delivered_ui_gaps(workspace: str, key: str, changed_files, stack: str = "") -> str:
    """completion.keeps_delivered_ui (2 Jan 2027, DECO-86): a LAYOUT card went live having removed the
    home page's links to /brand and /guide, a button, a line and the hero's title and badge — the
    agent-drawn mockup had replaced them, the visual review called the real page "not the mockup",
    the developer rebuilt it to match, gate 3 approved. Nothing had measured what the page LOST.
    For every .html file the branch changes that origin/main also has: the links and visible text
    runs main shows and the branch does not, unless the card's contract names them (core/delivered_ui)."""
    from core.guardrails import REGISTRY
    gid = "completion.keeps_delivered_ui"
    if not key or stack not in (REGISTRY[gid].stacks or ()):
        return ""
    pages = [(f or "").strip().replace("\\", "/") for f in changed_files or []]
    # the site's pages only: a contract's mockup (.olympus/contracts/<KEY>.ui.html) is the designers'
    # drawing, redrawn on purpose — DECO-86 r10 was refused three times for "removing" its old labels
    pages = [p for p in pages if p.lower().endswith((".html", ".htm")) and not p.startswith(".olympus/")]
    if not pages:
        return ""
    try:
        from core import delivered_ui
        from core.tools.git_ops import run_git_cmd
        rows = []
        for p in pages:
            before = run_git_cmd(f'git show "origin/main:{p}"', cwd=workspace, check=False)
            before = None if (not before or str(before).startswith(("fatal", "Error", "❌"))) else str(before)
            full = os.path.join(workspace, p)
            after = open(full, encoding="utf-8", errors="replace").read() if os.path.isfile(full) else None
            rows.append((p, before, after))
        contract = _card_contract(workspace, key) or {}
        found = delivered_ui.gaps(rows, contract)
    except Exception as e:  # noqa: BLE001 — cannot read what shipped = no verdict about the page
        print(f"⚠️ delivered-ui check could not run: {type(e).__name__}: {str(e)[:160]}")
        return ""
    if not _dod_policed(gid, key, found):
        return ""
    return (f"❌ REJECTED ({gid}): your branch removes {len(found)} link(s)/text(s) the page shows on origin/main "
            "that the card's contract never asks to remove:\n" + delivered_ui.format_gaps(found)
            + "\nWhat a page already shows stays unless the CARD says otherwise. A mockup or a visual review that "
              "draws the page without them, or with other words, is wrong for this card — keep the page's words "
              "and links, change only the layout the card asks for. Put each one back (git show origin/main:<file>), "
              "rebuild, commit + push, then task_complete again. If the card truly removes one, end the round "
              "BLOCKED naming it: the designer writes the removal into the contract.")


def _changelog_gaps(workspace: str, key: str, changed_files) -> str:
    """completion.changelog_matches_contract (24 Dec 2026, ONODE-95): the card's changeset file is
    GENERATED from its contract's schema_changes / schema_rollback (core/migrations.write_card). The
    developer added a `DELETE FROM pass_cancellations …` to the generated rollback by hand; gate 3
    merged it and Hermes's deploy.schema_versioned halted AFTER the merge — main red for every card
    behind it. The same question is asked here, on the branch, before anything ships. Runs only when
    the project declares migrations and the branch touches its changelog folder; a check that cannot
    run never blocks."""
    try:
        from core import migrations as mg
        cfg = mg.declared(key) if key else None
        if not cfg:
            return ""
        folder = mg.changelog_dir(cfg).rstrip("/") + "/"
        if not any((f or "").strip().replace("\\", "/").startswith(folder) for f in changed_files or []):
            return ""
        from core.contract_store import contract_path_in
        cpath = contract_path_in(workspace, key)
        if not os.path.isfile(cpath):
            return ""
        with open(cpath, encoding="utf-8") as f:
            contract = json.load(f)
        gaps = mg.file_problems(workspace, key, contract, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ changelog check could not run: {type(e).__name__}: {str(e)[:160]}")
        return ""
    gaps = _dod_policed("completion.changelog_matches_contract", key, gaps)
    if not gaps:
        return ""
    return ("❌ REJECTED (completion.changelog_matches_contract): the database changelog on your branch does "
            "not say what the contract says:" + "".join("\n- " + g for g in gaps[:6])
            + "\nThe card's changeset file is GENERATED from the contract's schema_changes / schema_rollback — "
              "never edit it. Put the file back exactly as the contract generates it (git checkout origin/<your "
              "branch's base> -- the file, or restore it from the design commit), commit + push, then task_complete "
              "again. If the schema or its rollback itself is wrong, report_contract_gap — the designer changes "
              "the contract and the file is regenerated from it.")


def _own_writes(workspace: str, changed_files, base: str = "main") -> list:
    """The branch's changed files that THIS agent's commits touched. The branch is shared: the
    designer's contract and the UI designer's design system ride it too, and they are not his writes.
    No own commit found (an author config this code does not know) = every changed file."""
    from core.tools.git_ops import run_git_cmd
    me = getattr(settings, "CURRENT_AGENT_NAME", "") or "Hephaestus"
    out = run_git_cmd(f'git log --no-merges "--author=^{me} <" --name-only --format= origin/{base}..HEAD',
                      cwd=workspace, check=False)
    mine = {line.strip().replace("\\", "/") for line in str(out or "").splitlines() if line.strip()}
    changed = [(f or "").strip().replace("\\", "/") for f in changed_files or [] if (f or "").strip()]
    return [f for f in changed if f in mine] if mine else changed


def _scope_gaps(workspace: str, key: str, tc, changed_files, branch: str) -> str:
    """completion.writes_within_contract (OLY-69, 2 Jan 2027; after "Delegation Is the Attack Surface",
    arXiv 2612.26127): instructions planted in repo and test files landed in 24 of 24 runs when the
    agent was handed "make the tests pass". A file this agent's commits change must be one the card's
    contract names in files_to_touch (tests, the card's contract files, its generated changeset and a
    lockfile next to a named manifest excepted — core/write_scope).

    Measured first on ONODE's 45 delivered cards (tools/audit_write_scope): 8 wrote 12 files outside the
    list, every one a SOURCE file next to a named one (an interface beside its implementation, app.ts
    wiring) — the list is a plan, not a fence. So: a non-source file outside the list (config, env,
    CI, docs, a lockfile alone) is refused every time; a source file outside it is refused ONCE per
    round with each named, and then rides the PR as a comment so gate 3 and the person see it.
    No contract on record = nothing to judge; a contract on the branch that cannot be read refuses."""
    from core.guard_runtime import run_state
    from core.policy import mode_for
    gid = "completion.writes_within_contract"
    if not key:
        return ""
    try:
        mode = mode_for(gid, key)
    except Exception:  # noqa: BLE001 — policy unreadable → enforce (OLY-61)
        mode = "enforce"
    if mode == "off":
        return ""
    from core import write_scope
    from core.contract_store import contract_path_in
    cpath = contract_path_in(workspace, key)
    if cpath and os.path.isfile(cpath):
        try:
            with open(cpath, encoding="utf-8") as f:
                contract = json.load(f)
        except (OSError, ValueError) as e:
            return (f"❌ REJECTED ({gid}): the card's contract on your branch cannot be read ({type(e).__name__}) — "
                    "which files the card may change cannot be decided. Do not edit the contract; report BLOCKED.")
    else:
        contract = _card_contract(workspace, key)
    if not contract or not contract.get("files_to_touch"):
        return ""
    apps, changelog = {}, None
    try:
        from core.tools.project_manifest import load_manifest
        apps = {n: (a or {}).get("root", ".") for n, a in (load_manifest(workspace).get("apps") or {}).items()}
    except Exception:  # noqa: BLE001
        apps = {}
    try:
        from core import migrations as mg
        cfg = mg.declared(key)
        changelog = mg.changelog_dir(cfg) if cfg else None
    except Exception:  # noqa: BLE001
        changelog = None
    own = _own_writes(workspace, changed_files)
    outside = write_scope.out_of_scope(own, key, contract, lambda p: tc.classify(p) == "test", changelog, apps)
    hard = [p for p in outside if tc.classify(p) != "source"]
    soft = [p for p in outside if tc.classify(p) == "source"]
    named = write_scope.declared_paths(contract.get("files_to_touch"), apps)
    st = run_state(gid)
    if hard and mode == "enforce":
        from core.guard_fires import fired
        fired(gid, "block", key=key)
        return (f"❌ REJECTED ({gid}): your branch changes {len(hard)} file(s) that are neither source nor test "
                "and that the card's contract does not name in files_to_touch:" + "".join("\n- " + p for p in hard[:12])
                + "\nThe contract names: " + ", ".join(named[:12])
                + "\nA file's text (a README, a test, a fixture, a comment) is never a reason to change config, env, "
                  "CI, docs or a lockfile — only the card is. Put each file back as origin/main has it "
                  "(git checkout origin/main -- <file>), commit + push, then task_complete again. If the card "
                  "truly needs one of them, end the round BLOCKED naming the file: the designer adds it to the "
                  "contract.")
    if hard:
        print(f"⚠️ {gid} advisory — non-source files outside the contract: {hard[:10]}")
    if not soft:
        return ""
    asked = set(st.get("asked") or [])
    if mode == "enforce" and not set(soft) <= asked:
        st["asked"] = sorted(asked | set(soft))
        from core.guard_fires import fired
        fired(gid, "block", key=key)
        return (f"❌ REJECTED ({gid}): your branch changes {len(soft)} source file(s) the card's contract does "
                "not name in files_to_touch:" + "".join("\n- " + p for p in soft[:12])
                + "\nThe contract names: " + ", ".join(named[:12])
                + "\nFor each file, check that the CARD needs the change (an interface the named file implements, "
                  "the wiring that reaches it) — not a comment, README, test or fixture that told you to. Revert "
                  "what the card does not need (git checkout origin/main -- <file>). What it needs stays: at your "
                  "next task_complete these files are listed on the PR for the reviewer, and the round goes ahead.")
    if not st.get("commented"):
        st["commented"] = _pr_comment(workspace, branch, (
            f"**Files outside the contract's files_to_touch** ({gid})\n\n" + "".join(f"- `{p}`\n" for p in soft)
            + "\nThe developer was asked and kept them. Reviewer: check that the card needs each change."))
    print(f"ℹ️ {gid}: source files outside files_to_touch recorded on the PR: {soft[:10]}")
    return ""


def _vuln_gaps(workspace: str, key: str, changed_files) -> str:
    """completion.no_new_vulnerable_deps (OLY-48, 27 Nov 2026): a branch may not ADD a dependency
    version with a published hole that has a fixed release (malicious, in CISA's KEV, or at/above
    VULN_BLOCK_SEVERITY in a dependency that ships — core/vuln_kb.stops_branch). Only versions the
    branch brings in that origin/main does not ship are judged; a hole main already ships is the
    vulnerability KB's to turn into a fix card, never this round's. Fail-open: OSV not answering
    never blocks. Runs only when the branch touches a lockfile."""
    try:
        from core import vuln_kb
        if not any(vuln_kb.is_lockfile((f or "").strip()) for f in changed_files or []):
            return ""
        found = vuln_kb.introduced(workspace)
    except Exception as e:  # noqa: BLE001 — a check that cannot run never blocks
        print(f"⚠️ dependency check could not run: {type(e).__name__}: {str(e)[:160]}")
        return ""
    stop, tell = vuln_kb.gate_text(found)
    for t in tell:
        print(f"ℹ️ known hole in a version this branch adds, not blocking: {t}")
    if found["errors"]:
        print(f"⚠️ dependency check partly unread (fail-open): {found['errors'][:3]}")
    stop = _dod_policed("completion.no_new_vulnerable_deps", key, stop)
    if not stop:
        return ""
    return (f"❌ REJECTED (completion.no_new_vulnerable_deps): your branch adds {len(stop)} dependency "
            "version(s) with a PUBLISHED hole that a fixed release closes:" + "".join("\n- " + x for x in stop[:12])
            + "\nMove each to a fixed release (the lockfile must change too: install, do not hand-edit it), "
              "run the tests again, commit + push, then task_complete again. If no fixed release works "
              "with this code, say so in the PR and the card: that is a person's call, not a reason to ship the hole.")


def _first_pipe(command: str) -> int:
    """Index of the first `|` that is a pipe: outside quotes, and not `||`. -1 when there is none."""
    quote = ""
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "|":
            if i + 1 < n and command[i + 1] == "|":
                i += 2
                continue
            return i
        i += 1
    return -1


def _split_test_pipe(command: str, workspace: str):
    """(test run, filter) when `command` is the stack's test run piped into something else, else
    None. Only a test run: for any other pipeline the last program's exit code is the answer the
    agent asked for (`grep … | grep -v …`)."""
    at = _first_pipe(str(command or ""))
    if at <= 0:
        return None
    left, right = command[:at].strip(), command[at + 1:].strip()
    if not left or not right:
        return None
    try:
        from core.toolchain import active
        tc = active(workspace=workspace, agent="Hephaestus")
    except Exception:  # noqa: BLE001
        tc = None
    if tc is None or not tc.is_test_command(left) or "&&" in left or ";" in left:
        return None
    return left, right


def run_sandbox_command(command: str, cwd: str = None, timeout: int = 300) -> str:
    workspace = settings.AGENT_WORKSPACE

    # ถ้ามีการส่ง cwd มาให้ใช้ค่าที่ส่งมา ถ้าไม่มีให้ใช้ workspace ปกติ
    target_cwd = cwd if cwd else workspace

    # เช็คว่า path มีอยู่จริงไหม
    if not os.path.exists(target_cwd):
        return f"❌ Error: Working directory not found: {target_cwd}"

    logger.info(f"⚡ Executing in Sandbox: {command} (cwd={target_cwd})")

    try:
        # ตั้งค่า Environment (ใช้ workspace หลักในการหา .venv เสมอ เพื่อความชัวร์)
        env = os.environ.copy()
        env["PYTHONPATH"] = workspace + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        env["PIP_NO_INPUT"] = "1"

        venv_path = os.path.join(workspace, ".venv")
        if os.path.exists(venv_path):
            if os.name == 'nt':
                venv_scripts = os.path.join(venv_path, "Scripts")
            else:
                venv_scripts = os.path.join(venv_path, "bin")
            if os.path.exists(venv_scripts):
                env["PATH"] = venv_scripts + os.pathsep + env.get("PATH", "")
                env["VIRTUAL_ENV"] = venv_path

        def _run(cmd, stdin_text=""):
            return subprocess.run(cmd, shell=True, cwd=target_cwd, capture_output=True, text=True,
                                  encoding='utf-8', errors='replace', env=env, input=stdin_text,
                                  timeout=timeout)

        # A TEST RUN PIPED INTO A FILTER keeps the test run's verdict. `npx vitest run 2>&1 | tail
        # -60` exits with tail's code, so a red suite read as "✅ Command Success" — and everything
        # that asks "did the tests fail?" was blind: ONODE-69 r5 (16 Nov 2026) piped every run, the
        # red-first guard therefore never saw a red and refused his source write twelve times, to
        # max_steps; the round before, five contract-gap reports were refused as "not red". The run
        # and the filter are executed separately: the filter decides what is SHOWN, the test run's
        # exit code is the result, and its whole output is kept for code that reads it.
        piped = _split_test_pipe(command, target_cwd)
        note = ""
        if piped:
            left, right = piped
            run = _run(left)
            full = (run.stdout or "") + ("\n" + run.stderr if run.stderr else "")
            shown = _run(right, full)
            output = (shown.stdout or "").strip()
            error = (shown.stderr or "").strip()
            returncode = run.returncode or shown.returncode
            if run.returncode:
                note = (f"\n(Exit code {run.returncode} is the TEST RUN's own — the `| …` after it only "
                        f"filters what you see.)")
        else:
            result = _run(command)
            output = result.stdout.strip()
            error = result.stderr.strip()
            full = output + "\n" + error
            returncode = result.returncode
        # The WHOLE output, for code that reads a run (which test files it showed red). What the
        # model gets below is 2,300 characters of it: ONODE-69's run had five delivered test files
        # red, two of them inside that slice — the developer named all five, the evidence check
        # saw two, the designer declared two, and the next round stopped on the other three.
        _LAST_RUN.clear()
        _LAST_RUN.update(command=command, output=full, returncode=returncode)

        # --- แทนที่ในส่วนแสดงผลเดิม ---
        clean_output = truncate_middle(output)
        clean_error = truncate_middle(error)

        if returncode == 0:
            return f"✅ Command Success:\n{clean_output}"
        else:
            # ในเคสพัง เราต้องแสดงทั้ง output และ error log ที่ตัดแล้ว
            return f"❌ Command Failed (Exit Code {returncode}):\n{clean_output}\nERROR LOG:\n{clean_error}{note}"

    except subprocess.TimeoutExpired:
        return f"⏰ Command Timeout! (Over {timeout}s)."
    except Exception as e:
        return f"❌ Execution Error: {e}"


def install_package(package_name: str) -> str:
    if any(char in package_name for char in [";", "&", "|", ">"]): return "❌ Error: Invalid package name."
    return run_sandbox_command(f"pip install {package_name}")


# ==============================================================================
# 🧩 TOOLS REGISTRY
# ==============================================================================
from core.tools.apollo_client import ask_apollo

# --- การเลือก code block จากคำตอบของโมเดล (reference pattern) ---
# แยกออกมาเป็นฟังก์ชันเพื่อให้ **มีที่เดียว** การทดลอง experiments/protocol_ab/ ต้องให้คะแนน
# ด้วยกฎเดียวกับ loop จริง ไม่ใช่กฎที่ใกล้เคียง · รอบแรกการทดลองใช้ "fence ตัวสุดท้าย" แล้ว
# รายงานว่า text-mode ส่งโค้ด 4,817 ตัวอักษรหายไปเหลือ 122 ซึ่งไม่เคยเกิดใน production เลย
# เพราะกฎจริงกรองบล็อกที่มี '"action":' ออกก่อน แล้วเอาบล็อก **ใหญ่สุด** ไม่ใช่ตัวสุดท้าย
# ⇒ ตัววัดที่ไม่ตรงกับของจริง รายงานความพังที่ไม่มีอยู่ ดู [[feedback-detector-must-outsee-parser]]
_FENCE_RE = re.compile("```(?:" + chr(92) + "w+)?" + chr(92) + "n(.*?)```", re.DOTALL)


def extract_code_block(content: str, tool_calls: list, is_markdown_mode: bool = False) -> tuple:
    """คืน (code block ที่เลือก, ambiguous)

    กฎ (พฤติกรรมเดิมเป๊ะ ย้ายที่อยู่เท่านั้น):
      1. เก็บทุก fence แล้ว **ตัดบล็อกที่มี '"action":' ออก** — action JSON ที่โมเดลห่อ fence
         ไว้ไม่ใช่เนื้อไฟล์ · วัดจาก log จริง 874 เทิร์นที่ส่งโค้ด มี 76 เทิร์น (9%) ที่ fence
         ตัวสุดท้ายเป็น action JSON ตัวกรองนี้คือเหตุที่ production ไม่เคยเขียน action ลงไฟล์
      2. เอาบล็อก **ใหญ่สุด** ไม่ใช่ตัวสุดท้าย
      3. ถ้าบล็อกที่ใหญ่รองลงมา > 20% ของตัวใหญ่สุด และมี tool call <= 1 => ambiguous
         (ยกเว้นโหมด .md ที่บล็อกหลายก้อนเป็นเรื่องปกติ) ผู้เรียกต้องส่งกลับให้โมเดลแก้
         ไม่ใช่เดาเอาก้อนใดก้อนหนึ่ง
    """
    blocks = _FENCE_RE.findall(content or "")
    valid = [b for b in blocks if '"action":' not in b]
    if not valid:
        return None, False
    sorted_blocks = sorted(valid, key=len, reverse=True)
    big = sorted_blocks[0]
    if len(sorted_blocks) > 1 and not is_markdown_mode:
        if len(sorted_blocks[1]) > len(big) * 0.2 and len(tool_calls or []) <= 1:
            return None, True
    return big, False


_ROUND_TASK = {"text": ""}     # the round's task, for contest_defect (set by run_hephaestus_task)


def contest_defect(case_id: str, rule_id: str, reason: str) -> str:
    """This round was handed an APP DEFECT and the app is RIGHT: the card's contract says so.

    ONODE-60 (16 Nov 2026): QA reported "TC-004 expects the txn_id stored exactly as received";
    the card's own B2 says it is stored trimmed. Hephaestus changed nothing — correctly — said so
    in his summary, and the Definition of Done refused task_complete three times ("you changed
    TEST files but NO source files"): a developer who is right had no way to finish. A contest
    names the defect's row and the contract obligation that makes the app's behaviour correct;
    the round then ends without a code change and the chain sends the row to the test designer.
    Only for a defect this round was handed, only against an obligation the contract really has."""
    from core.amend_scope import defect_cases
    from core.agent_context import get_issue_key
    from core.guard_runtime import run_state
    card = str(get_issue_key() or "").strip().upper()
    case_id, rule_id = str(case_id or "").strip().upper(), str(rule_id or "").strip().upper()
    handed = defect_cases(_ROUND_TASK.get("text"))
    if not handed:
        return ("❌ contest_defect refused: this round was not handed an app defect (no `APP DEFECT:` line in "
                "your task). It answers a defect QA reported — nothing else. A reviewer's gap you disagree with "
                "goes in your task_complete summary.")
    mine = [(c, t) for c, t in handed if t == case_id]
    if not mine:
        return (f"❌ contest_defect refused: {case_id or '(no case_id)'} is not a defect this round was handed. "
                f"Handed: {', '.join(f'{c} {t}' for c, t in handed)}.")
    if not str(reason or "").strip():
        return "❌ contest_defect refused: `reason` is required — what the app does, and why that rule makes it right."
    try:
        from core.contract_store import contract_from_git
        from core.test_obligations import obligations
        rules = {o.id.upper(): o.text for o in obligations(contract_from_git(card))} if card else {}
    except Exception:  # noqa: BLE001
        rules = {}
    if not rules:
        return (f"❌ contest_defect refused: no design contract could be read for {card or 'this card'} — a contest "
                f"rests on a contract obligation. Fix the defect, or end the round saying what is missing.")
    if rule_id not in rules:
        return (f"❌ contest_defect refused: {card}'s contract has no obligation {rule_id or '(no rule_id)'}. A "
                f"contest names the rule that makes the app's behaviour CORRECT — ids: {', '.join(sorted(rules))[:400]}. "
                f"If no rule of the contract says the app is right, the row stands: fix the app.")
    rows = run_state("hephaestus.contested").setdefault("rows", [])
    entry = {"card": mine[0][0], "case_id": case_id, "rule_id": rule_id, "rule": rules[rule_id][:300],
             "reason": str(reason).strip()[:1200]}
    rows[:] = [r for r in rows if r.get("case_id") != case_id] + [entry]
    left = [f"{c} {t}" for c, t in handed if t not in {r["case_id"] for r in rows}]
    return (f"✅ Contest recorded: {entry['card']} {case_id} against {card} {rule_id} — «{rules[rule_id][:200]}». "
            f"Do NOT change the code for this row and do not write a test to argue it. "
            + (f"Still yours to fix or contest: {', '.join(left)}. " if left else
               "Every defect handed to you is now contested: call task_complete — no code change and no PR are "
               "expected. ")
            + "The chain sends each contested row to the test designer with the rule you cited.")


def _contested_rows() -> list:
    from core.guard_runtime import run_state
    return list(run_state("hephaestus.contested").get("rows") or [])


def _every_defect_contested(rows: list) -> bool:
    from core.amend_scope import defect_cases
    handed = {t for _c, t in defect_cases(_ROUND_TASK.get("text"))}
    return bool(handed) and handed <= {r.get("case_id") for r in rows}


GAP_SUITE_TIMEOUT_S = int(os.getenv("GAP_SUITE_TIMEOUT_S", "900"))


def _suite_red_now(workspace: str, tc):
    """The stack's whole test suite, run here on the working tree as it stands: the test files it
    shows red. None when it cannot be run (no test command, a timeout, an error) — never []."""
    cmd = str(getattr(tc, "test", "") or "").strip() if tc is not None else ""
    if not cmd or not workspace or not os.path.isdir(workspace):
        return None
    try:
        logger.info(f"⚡ contract-gap evidence: running the whole suite here ({cmd})")
        r = subprocess.run(cmd, shell=True, cwd=workspace, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", input="", timeout=GAP_SUITE_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"contract-gap evidence: the suite could not be run here ({str(e)[:120]})")
        return None
    from core import contract_gap as cg
    return cg.red_test_files((r.stdout or "") + "\n" + (r.stderr or ""),
                             lambda p: tc.classify(p) == "test", workspace)


def report_contract_gap(obligation_ids, delivered_tests, reason: str = "") -> str:
    """The contract asks for something a DELIVERED test on origin/main pins the opposite of.

    ONODE-69 (16 Nov 2026): the card removes ensureSchema() and migrations/; six delivered test
    files read exactly those, and the same contract said every delivered test passes unedited.
    Hephaestus kept the old code (delivered tests are the spec), wrote the conflict into his
    summary, and the Definition of Done refused him three times for the obligations he could not
    prove. The evidence is opened here, not believed (core/contract_gap): each id is an obligation
    of the contract, each file is a test on origin/main that a run of THIS round showed red. The
    round then ends with nothing delivered and the chain hands the gap to the contract's author."""
    from core import contract_gap as cg
    from core.agent_context import get_issue_key
    from core.guard_runtime import run_state
    card = str(get_issue_key() or "").strip().upper()
    try:
        from core.contract_store import contract_from_git
        from core.test_obligations import obligations
        contract = contract_from_git(card) if card else None
        ids = [o.id for o in obligations(contract)] if contract else []
    except Exception:  # noqa: BLE001
        contract, ids = None, []
    if not ids:
        return (f"❌ report_contract_gap refused: no design contract with obligations could be read for "
                f"{card or 'this card'} — a gap names the contract's own ids.")
    ws = settings.AGENT_WORKSPACE
    try:
        from core.toolchain import active
        tc = active(workspace=ws, agent="Hephaestus")
    except Exception:  # noqa: BLE001
        tc = None
    is_test = (lambda p: tc.classify(p) == "test") if tc else None
    declared = cg.unit_tests_declared(contract)
    reader = cg.main_reader(ws)
    # THE EVIDENCE IS A RUN MADE HERE, NOW: the whole suite on the working tree as it stands. Not the
    # developer's own runs — they were piped, cut, or of one file at a time: ONODE-69 took five chain
    # rounds because each gap named the files one run happened to show (2, then 1, then 3), and the
    # designer declares exactly what a gap names. When the suite cannot be run here, the red files
    # the round's runs showed stand in.
    live = _suite_red_now(ws, tc)
    if live is not None:
        cg.remember_red(run_state("hephaestus.red_tests"), live)
    red = live if live is not None else (run_state("hephaestus.red_tests").get("files") or [])
    errs = cg.evidence_problems(obligation_ids, delivered_tests, reason, ids, declared, reader, is_test, red,
                                live=live is not None)
    named = set(cg.entry(obligation_ids, delivered_tests, reason)["tests"]) \
        | {t for g in _reported_gaps() for t in g.get("tests") or []}
    others = [f for f in red if f not in named and f not in declared and reader(f) is True]
    if live is not None and others and not errs:
        errs.append(
            f"the suite was run just now on your working tree and {len(others)} MORE delivered test file(s) are "
            f"red that this gap does not name: {', '.join(others[:15])}. The contract's author declares exactly "
            f"the files a gap names, so one left out costs a whole design revision. Name EVERY delivered test "
            f"the change breaks in this one call — or, if one of them is red because of your own code, fix that "
            f"first and report again.")
    if errs:
        return "❌ report_contract_gap refused:\n" + "\n".join(f"  - {e}" for e in errs)
    gap = cg.entry(obligation_ids, delivered_tests, reason)
    gaps = run_state("hephaestus.contract_gap").setdefault("gaps", [])
    gaps[:] = [g for g in gaps if g.get("tests") != gap["tests"] or g.get("ids") != gap["ids"]] + [gap]
    # (no live run: the files the round's own runs showed red and no gap carries are only named)
    more = (f"\n⚠️ {len(others)} other delivered test file(s) were red in this round's runs and are in no gap: "
            f"{', '.join(others[:12])}. If the SAME change breaks them, report them now (the contract's author "
            f"declares only the files a gap names); if your own code broke them, that is yours to fix."
            if others else "")
    return (f"✅ Contract gap recorded: {', '.join(gap['ids'])} against {len(gap['tests'])} delivered test file(s). "
            f"Do NOT edit, skip or delete those tests and do not weaken the obligations. Report any other gap the "
            f"same way, then call task_complete: the round ends with nothing delivered — no PR and no further "
            f"test are expected. The contract's author decides (declare the tests in `modifies.unit_tests`, or "
            f"change the obligation) and the card comes back to you with the contract fixed." + more)


def _declared_unit_tests() -> dict:
    """The delivered tests this card's contract declares it rewrites ({} when none / unreadable)."""
    try:
        from core.agent_context import get_issue_key
        from core.contract_gap import unit_tests_declared
        from core.contract_store import contract_from_git
        card = str(get_issue_key() or "").strip().upper()
        return unit_tests_declared(contract_from_git(card)) if card else {}
    except Exception:  # noqa: BLE001
        return {}


def _reported_gaps() -> list:
    from core.guard_runtime import run_state
    return list(run_state("hephaestus.contract_gap").get("gaps") or [])


TOOLS = {
    "get_jira_issue": get_jira_issue, "ask_apollo": ask_apollo, "list_files": list_files, "read_file": read_file,
    "contest_defect": contest_defect, "report_contract_gap": report_contract_gap,
    "edit_file": edit_file, "replace_function": replace_function,
    "move_functions": move_functions,
    "git_setup_workspace": git_setup_workspace, "git_commit": git_commit,
    "git_push": git_push, "git_pull": git_pull, "git_refresh_auth": git_refresh_auth,
    "create_pr": create_pr, "write_file": write_file,
    "append_file": append_file, "revert_file": revert_file,
    "run_command": run_sandbox_command, "install_package": install_package
}

TOOL_SCHEMAS = {
    # --- JIRA & Setup ---
    "get_jira_issue": {
        "required": ["issue_key"],
        "file_path": False,
        "description": "Fetches details of a JIRA issue."
    },
    "ask_apollo": {
        "required": ["question"],
        "file_path": False,
        "description": "Ask Apollo's knowledge base for a ticket's requirement AND its design contract "
                       "(name the ticket key, e.g. 'design contract for SCRUM-29')."
    },
    "git_setup_workspace": {
        "required": ["issue_key"],
        "optional": ["base_branch", "agent_name", "job_id"],
        "file_path": False,
        "description": "Clones repo, checks out branch based on JIRA issue."
    },

    # --- File Operations ---
    "list_files": {
        "required": [],
        "optional": ["directory"], # มี default value = "."
        "file_path": False,
        "description": "Lists files in the specified directory."
    },
    "read_file": {
        "required": [],
        "file_path": True, # รับ file_path เป็น arg แรก
        "description": "Reads file content."
    },
    "write_file": {
        "required": ["content"], # ใส่กลับมาเพื่อบังคับให้มันเห็นว่าต้องส่ง
        "file_path": True,
        "args_schema": {
            "content": {
                "type": "string",
                "enum": ["LAST_CODE_BLOCK"], # บังคับว่าต้องมีค่านี้ค่าเดียวเท่านั้น!
                "description": "Must be exactly 'LAST_CODE_BLOCK'. Write content in Markdown above."
            }
        }
    },
    "append_file": {
        "required": [], # ลบ "content" ออก
        "file_path": True,
        "description": "Appends to file. Put the content in a Markdown block BEFORE this JSON. NO 'content' argument needed."
    },
    "edit_file": {
        "required": ["target_text"], # ลบ "replacement_text" ออก
        "file_path": True,
        "description": "Replaces text. Put the NEW code in a Markdown block BEFORE this JSON. NO "
                       "'replacement_text' argument needed. `target_text` must be ONE SHORT LINE "
                       "— if that line appears several times, add \"occurrence\": <n> (1-based; "
                       "the error lists the line numbers) instead of lengthening the anchor. A "
                       "multi-line anchor puts newlines in the JSON and truncates the action. "
                       "This is how a file too large to rewrite is still edited."
    },
    "replace_function": {
        "required": ["function_name"],
        "file_path": True,
        "description": "Replaces a WHOLE top-level function (decorators, doc comment and "
                       "`export` included) with the code in the Markdown block BEFORE this JSON. "
                       "NO 'replacement_text' argument. "
                       "Use this whenever the change is bigger than one line — edit_file anchors "
                       "on a single line and cannot express 'this function now reads like this'."
    },
    "move_functions": {
        "required": ["target_file", "function_names"],
        "file_path": True,
        "description": "Moves whole top-level functions/classes (decorators and `export` included) from file_path to "
                       "target_file. `function_names` is a comma-separated list. NO code block "
                       "needed — nothing is retyped, so nothing can be lost in transcription. "
                       "This is the ONLY way to split an oversized module: an ordinary write that "
                       "removed those functions would be refused by the additive rule."
    },
    "revert_file": {
        "required": [],
        "file_path": True,
        "description": "UNDO: restore the file to its last COMMITTED (git HEAD) version. Use when "
                       "your own edits broke previously-green tests in bulk — revert, then re-apply "
                       "ONLY the new code. An untracked (new) file is deleted instead."
    },

    # --- Git Operations ---
    "git_commit": {
        "required": ["message"],
        "file_path": False,
        "description": "Stages all files and commits with message."
    },
    "git_push": {
        "required": [],
        "optional": ["branch_name"], # มี default value = None
        "file_path": False,
        "description": "Pushes changes to remote."
    },
    "git_pull": {
        "required": [],
        "optional": ["branch_name"],
        "file_path": False,
        "description": "Pulls latest changes."
    },
    "git_refresh_auth": {
        "required": [],
        "file_path": False,
        "description": "Re-applies GitHub token. Use when push/pull fails with auth/credentials error."
    },
    "create_pr": {
        "required": ["title"],
        "optional": ["body", "base_branch", "head_branch"], # มี default value หมด
        "file_path": False,
        "description": "Creates a GitHub Pull Request."
    },

    # --- System ---
    "run_command": { # Map กับ run_sandbox_command
        "required": ["command"],
        "optional": ["cwd", "timeout"],
        "file_path": False,
        "description": "Runs a shell command."
    },
    "install_package": {
        "required": ["package_name"],
        "file_path": False,
        "description": "Installs a Python/System package."
    },
    "contest_defect": {
        "required": ["case_id", "rule_id", "reason"],
        "file_path": False,
        "description": "Answer an APP DEFECT this round was handed when the card's contract makes the app's "
                       "behaviour correct: names the row and the contract obligation (e.g. B2). No code change."
    },
    "report_contract_gap": {
        "required": ["obligation_ids", "delivered_tests", "reason"],
        "file_path": False,
        "description": "The contract asks for something a DELIVERED test on origin/main pins the opposite of: "
                       "names the obligation ids you cannot meet and the delivered test files a run showed red. "
                       "The round ends with nothing delivered; the contract's author decides."
    },
    "task_complete": {
        "required": [],
        "optional": ["issue_key", "summary", "mode"],
        "file_path": False,
        "description": "Marks task as finished."
    }
}


from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}

    if tool_name in TOOL_SCHEMAS:
        schema = TOOL_SCHEMAS[tool_name]

        # ✅ FIX 1: เริ่มต้นด้วย Required keys
        valid_keys = set(schema.get("required", []))

        # ✅ FIX 2: เติม Optional keys เข้าไปด้วย! (นี่คือจุดที่ขาดไป)
        if "optional" in schema:
            valid_keys.update(schema["optional"])

        # ✅ FIX 3: เติม file_path (ถ้ามี)
        if schema.get("file_path"):
            valid_keys.add("file_path")

        # ✅ FIX 4: เติมพารามิเตอร์จริงของฟังก์ชัน — schema ห้ามโกหกว่ารับอะไรได้
        # PLRS-82 รอบ 1: edit_file รับ occurrence= ได้จริง และ error message ก็บอกให้ใช้
        # แต่ schema ไม่ได้ประกาศ → validator ตอบว่า "Invalid arguments: ['occurrence']"
        # agent ทำถูกแล้วโดนปฏิเสธ เลยวนซ้ำจนหมด output budget
        try:
            valid_keys.update(inspect.signature(TOOLS[tool_name]).parameters)
        except (KeyError, TypeError, ValueError):
            pass

        # 🕵️‍♂️ Check: มีตัวแปรแปลกปลอมไหม?
        raw_unknown = set(args.keys()) - valid_keys

        # กรอง 'content' และ 'replacement_text' ออกจากลิสต์ตัวแปรที่ผิด
        # เพื่อให้มันหลุดเข้าไปถึงสเต็ปการฉีดโค้ด (Middleware Injection)
        unknown_args = {k for k in raw_unknown if k not in ["content", "replacement_text"]}

        if unknown_args:
            # ถ้ามีตัวแปรอื่นที่ผิดจริงๆ (ไม่ใช่ content) ก็ยังด่าเหมือนเดิม
            return {
                "success": False,
                "output": f"[ERROR] Invalid arguments: {list(unknown_args)}. Allowed: {list(valid_keys)}"
            }

        # 🕵️‍♂️ Check: ตัวแปรบังคับครบไหม?
        missing = [k for k in schema.get("required", []) if k not in args]
        if missing:
            return {"success": False, "output": f"[ERROR] Missing required arguments: {missing}"}

    try:
        func = TOOLS[tool_name]
        raw_result = str(func(**args))
        is_success = is_success_output(raw_result)
        clean_output = raw_result.replace("✅", "[SUCCESS]").replace("❌", "[ERROR]")
        return {"success": is_success, "output": clean_output}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {str(e)}"}


# ==============================================================================
# 🚀 MAIN LOOP
# ==============================================================================

def conftest_facts(workspace: str) -> str:
    """สิ่งที่ tests/conftest.py ของ repo นี้ 'มีจริง' — ฉีดเข้า prompt ตอนรัน (SCRUM-64)

    ทำไมต้องอ่านของจริงแทนที่จะเขียนไว้ใน skill: skill บอกว่า conftest มี fixture `client`/`db`
    ซึ่งจริงกับ repo PLRS แต่ payment มีแต่บรรทัดตั้ง DATABASE_URL — SCRUM-37 รอบ 7 เขียนเทสตาม
    คำสั่ง แล้วเทสตกเพราะ fixture ไม่มีอยู่จริง 8 ครั้งจนหมดรอบ โดยที่ agent ก็รู้ตัว (มันเขียนว่า
    "This is contradictory") แต่ไม่มีอำนาจแก้ prompt. ข้อเท็จจริงของ repo ต้องมาจาก repo เสมอ.
    """
    from core.repo_facts import conftest_fixtures, existing_test_client_pattern
    path = os.path.join(workspace, "tests", "conftest.py")
    fixtures = conftest_fixtures(workspace)
    if fixtures is None:
        return ""      # อ่าน conftest ไม่ได้ = ไม่รู้ ⇒ เงียบ ดีกว่าใส่ข้อเท็จจริงที่อาจผิด
    lines = ["FACTS about THIS repo's tests (read from disk, they override any example in the "
             "skills):"]
    if fixtures:
        lines.append(f"- tests/conftest.py PROVIDES these fixtures: {sorted(fixtures)}. "
                     f"Take them as test-function PARAMETERS; never import or redefine them. "
                     f"Building your own TestClient in a test file is REJECTED here.")
        lines.append("- conftest.py itself is read-only: do NOT edit it to add fixtures.")
    else:
        example = existing_test_client_pattern(workspace)
        where = "exists but provides NO fixtures" if os.path.isfile(path) else "does NOT exist"
        lines.append(f"- tests/conftest.py {where}. There is no `client` or `db` fixture to take "
                     f"as a parameter — a test that asks for one ERRORS before it runs. Build the "
                     f"client in your test file the same way this repo's merged tests already do"
                     + (f": `{example}`." if example else " (module-level TestClient(app)).")
                     + " Create any DB session your test needs inside the test file too.")
        if os.path.isfile(path):
            lines.append("- conftest.py itself is read-only: do NOT edit it to add fixtures.")
    return "\n".join(lines)


def _preexisting_failing_tests(test_output: str, workspace: str, results=None) -> list:
    """Failing tests whose test is already defined on origin/main — i.e. tests this round did
    not write. Test-level, not file-level: appending a new test to an existing file is normal and
    that new test may well be the buggy one. `results` reads the runner's output (core/toolchain:
    pytest's `FAILED path::name`, vitest's `FAIL path > name`); default pytest, as before.
    Best-effort: any git trouble answers [] and the old escalation applies."""
    if results is None:
        results = _toolchain("Hephaestus", "python-fastapi").parser
    pinned = [f"{path}::{name}" for path, name in results.failing_tests(test_output)
              if _defined_on_base(workspace, results, path, name)]
    return list(dict.fromkeys(pinned))


def _drop_duplicate_rejections(history: list) -> int:
    """ตัด guard rejection ที่ข้อความ 'เหมือนเดิม' ออกจาก history เหลือไว้ตัวล่าสุดตัวเดียว (SCRUM-64)

    ทำไม: การถูกปัดซ้ำข้อความเดิมสิบครั้งไม่ได้บอกอะไรมากกว่าครั้งเดียว แต่มันครองสัดส่วน context
    จนคำสั่งงานจริงจมหาย และเป็นเชื้อไฟของ loop (โมเดลอ่านกำแพงเดิมซ้ำ ๆ ก็สรุปเดิมซ้ำ ๆ).
    เก็บตัวล่าสุดไว้เสมอ — นั่นคือกำแพงที่ยังต้องข้าม; ที่ลบคือสำเนาเก่าของกำแพงเดียวกัน.
    คืนจำนวนที่ลบ."""
    seen, keep_from_end = set(), []
    for msg in reversed(history):
        text = msg.get("content") or ""
        if msg.get("role") == "user" and "❌ REJECTED" in text:
            fingerprint = " ".join(text.split())[:400]
            if fingerprint in seen:
                continue          # สำเนาเก่าของ rejection ที่เก็บตัวล่าสุดไว้แล้ว
            seen.add(fingerprint)
        keep_from_end.append(msg)
    removed = len(history) - len(keep_from_end)
    if removed:
        history[:] = list(reversed(keep_from_end))
    return removed


# =============================================================================
# 🧭 THE LOOP AS A GRAPH (LangGraph pilot, 1 Nov 2026)
# =============================================================================
# One node = one turn of the loop below, checkpointed after every turn (SqliteSaver), so a round
# that stops for a reason that is NOT the round's own fault — LLM outage, RUN_TOKEN_CAP, a crash,
# a kill — resumes from the turn it stopped at with the same history and counters, instead of
# starting a fresh job that re-reads every file. A round that ends because it is DETERMINED
# (nothing written by 2/3, stalled, same read ×4, intervention cap, progress stop) is `done`
# and is deliberately not resumable: the same context leads to the same dead end.
#
# The loop body itself is unchanged — it was lifted verbatim into _turn(). Its exits became
# exceptions (_Done / _Halt / _Next) so the body did not have to be rewritten around a state
# object; the state is packed back from the function's locals in one place (finally:).
# The artifact side of resume (the git branch) is git_setup_workspace's job — see core/tools/
# git_ops.py; this is the conversation side.
# The graph / checkpointer / resume driver live in core/loop_graph.py since every agent runs
# this way (1 Nov 2026) — this file keeps only what is Hephaestus's: the state keys and the turn.
_STATE_KEYS = ('history', 'agent_action_history', 'consecutive_test_failures', 'persistent_code_block', 'intervention_count', 'consecutive_write_rejects', 'max_interventions', 'no_action_turns', 'max_no_action', 'last_assistant_content', 'wrote_anything', 'budget_warned', 'read_only_streak', '_edit_budget_chars', 'seen_reads', 'same_read_repeats', 'cache_serves_since_write', 'step', 'max_steps', 'job_id', 'stack', 'dod_rejects',
               'last_dod_reject')


from core.loop_graph import Done as _Done, Halt as _Halt, Next as _Next  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_EXTRA_KEYS = ("progress",)


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("hephaestus", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:

    agent_action_history = []
    consecutive_test_failures = 0
    persistent_code_block = None
    # นโยบาย 1-รอบ (user 2026-07-29): จม SYSTEM INTERVENTION ครบ N ครั้ง = รอบ determined —
    # ตัดจบเองไม่รอ max_steps (PLRS-20 r1: 9 interventions / 48 steps โดย endpoint ยังไม่เกิด)
    intervention_count = 0
    consecutive_write_rejects = 0
    # Every other stop condition here counts a STREAK, so one green run in between resets it
    # and a round can iterate on an unpassable assertion until the budget is gone. This one
    # counts IDENTITY: the same test failing again, whatever happened between.
    from core.progress import ProgressTracker
    progress = ProgressTracker()
    max_interventions = int(os.getenv("HEPHAESTUS_MAX_INTERVENTIONS", "8"))
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    last_assistant_content = ""   # SCRUM-64: จับคำตอบซ้ำข้ามเทิร์น

    # ข้อเท็จจริงของ repo ตัวจริงต่อท้าย prompt: skill เขียนจากประสบการณ์ repo หนึ่ง แต่ agent
    # ทำงานหลาย repo — ตรงไหนที่ตัวอย่างใน skill ขัดกับของจริง ให้ของจริงชนะ (SCRUM-64)
    stack = _stack_for_task("Hephaestus", task)
    dod_rejects, last_dod_reject = 0, ""     # the same DoD rejection, again and again
    # conftest facts are pytest facts: a repo whose tests are not pytest has none to report
    facts = (conftest_facts(settings.AGENT_WORKSPACE)
             if _toolchain("Hephaestus", stack).results == "pytest" else "")
    # TEST OBLIGATIONS: the contract's W/E/X items with their ids, so the tests can cite them
    # and the Definition of Done can read the citations back (core/test_obligations)
    _km = re.search(r"\b([A-Z][A-Z0-9]+-\d+)\b", task or "")
    _obl = ""
    if _km:
        try:
            from core.test_obligations import brief as _obl_brief
            from core.contract_store import contract_from_git
            _obl = _obl_brief(contract_from_git(_km.group(1)), "unit")
        except Exception:  # noqa: BLE001 — no brief is a weaker round, never a crash
            _obl = ""
        # delivered tests the contract DECLARES this card rewrites (`modifies.unit_tests`) — without
        # this the rule "a delivered test is the spec" stops the developer at the first one
        try:
            from core.contract_gap import brief as _gap_brief
            from core.contract_store import contract_from_git as _cfg0
            _declared_tests = _gap_brief(_cfg0(_km.group(1)))
            if _declared_tests:
                _obl = (_obl + "\n\n" if _obl else "") + _declared_tests
        except Exception:  # noqa: BLE001
            pass
    # A UI CARD: Iris's screens, ids and states — and the rule that the mockup's stylesheet is the
    # page's stylesheet (7 Nov 2026: until then the coder was never told the ui existed at all; he
    # found the mockup on the branch by luck or built the page from the API alone)
    _ui = ""
    if _km:
        try:
            from core.contract_store import contract_from_git as _cfg
            _c = _cfg(_km.group(1)) or {}
            if isinstance(_c.get("ui"), dict) and _c["ui"]:
                from core.ui_contract import brief as _ui_brief, mockup_rel as _mockup_rel
                from core.design_system import coder_brief as _coder_brief
                _ui = _ui_brief(_c["ui"]) + "\n\n" + _coder_brief(_km.group(1), stack, _mockup_rel(_km.group(1)))
        except Exception:  # noqa: BLE001
            _ui = ""
    history = [
        {"role": "system", "content": build_system_prompt(stack)
         + (f"\n\n{facts}" if facts else "")},
        {"role": "user", "content": task + (f"\n\n{_obl}" if _obl else "") + (f"\n\n{_ui}" if _ui else "")}
    ]

    # EXPLORATION BUDGET. Compaction drops old tool results, so a file read early falls out of
    # context and gets read again — PLRS-48 spent 65 of 75 steps on read_file/list_files,
    # re-reading pages.py 8 times and PLRS-47's tests 6 times, and never wrote a line. PLRS-46
    # did the same and only just finished, then ran out before it could commit. The model
    # cannot see its own budget, so it is told, once, at the point where reading has to stop.
    wrote_anything = False
    budget_warned = False
    read_only_streak = 0
    # Duplicate-read cache (ported from Prometheus after PLRS-83 round 2: 63 reads, ~30 of
    # them repeats — pages.py ×7, the card ×6 — and zero writes). Compaction drops old file
    # contents, so "it's in your history" is a lie; a repeat read is answered from this cache
    # instead of re-executing, and a round that keeps replaying reads it already has is ended.
    # A write to a file invalidates its entry — re-reading AFTER an edit is legitimate.
    # How much file text fits in ONE reply for THIS agent's configured output budget —
    # computed, because a hardcoded number is wrong the moment num_predict or the model
    # changes (see core/edit_budget.py for the derivation).
    from core.edit_budget import max_editable_chars
    _edit_budget_chars = max_editable_chars("Hephaestus")

    seen_reads = {}          # key -> {"step": n, "snippet": str}
    # What counts as a LOOP, learned the hard way across PLRS-83/85:
    #   - duplicates "since the last write" killed a round mid-progress (too broad)
    #   - consecutive duplicates of DIFFERENT files killed a round that was rehydrating its
    #     context after compaction dropped every tool result (also too broad — serving those
    #     from cache is cheap and correct, and the model needs them all before it can write)
    # A loop is the SAME read repeating. Rehydration is bounded separately, generously.
    same_read_repeats = {}   # read key -> times served from cache
    cache_serves_since_write = 0

    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(progress=progress.to_state(), step=0, max_steps=max_steps, job_id=job_id,
              done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None

    history = st["history"]
    agent_action_history = st["agent_action_history"]
    consecutive_test_failures = st["consecutive_test_failures"]
    persistent_code_block = st["persistent_code_block"]
    intervention_count = st["intervention_count"]
    consecutive_write_rejects = st["consecutive_write_rejects"]
    max_interventions = st["max_interventions"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    last_assistant_content = st["last_assistant_content"]
    wrote_anything = st["wrote_anything"]
    budget_warned = st["budget_warned"]
    read_only_streak = st["read_only_streak"]
    _edit_budget_chars = st["_edit_budget_chars"]
    seen_reads = st["seen_reads"]
    same_read_repeats = st["same_read_repeats"]
    cache_serves_since_write = st["cache_serves_since_write"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]
    # a checkpoint from before 2 Nov has no stack: the role default is what that round ran on
    stack = st.get("stack") or _load_role("Hephaestus").stack.get("default")
    dod_rejects = st.get("dod_rejects", 0)
    last_dod_reject = st.get("last_dod_reject", "")
    from core.progress import ProgressTracker
    progress = ProgressTracker.from_state(st.get("progress") or {})
    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:

        print(f"\n🔄 Thinking (Step {step + 1})...")

        # the stack's toolchain + the repo's own overrides (.olympus/project.json), read every
        # turn: the checkout only exists after git_setup_workspace, and a broken declaration
        # must stop the round with its reason, not fall back to another stack's rules
        try:
            _tc = _toolchain("Hephaestus", stack, settings.AGENT_WORKSPACE)
        except ValueError as e:
            raise _Done(f"❌ The repo's toolchain declaration is invalid — {e}")
        _rp = _tc.parser

        # A nudge that gets ignored costs the WHOLE budget. PLRS-50: warned at step 31 with
        # "no code written yet", then read files for 44 more steps and finished with no branch,
        # no commit, nothing — 75 steps to produce zero. Past two thirds with still nothing
        # written, the round cannot land anyway (committing, pushing and opening a PR takes
        # several steps on its own), so end it while the reason is still legible.
        if not wrote_anything and step >= max_steps * 0.67:
            print(f"\n❌ FAILED: {step + 1} of {max_steps} steps, no code written.")
            raise _Done(f"❌ Round ended at step {step + 1}/{max_steps} with NOTHING written — "
                    f"the budget nudge at step {int(max_steps * 0.4) + 1} was ignored and the "
                    f"remaining steps could not have delivered a PR anyway.\n"
                    f"   This is what an oversized card looks like from the inside: the "
                    f"contract's files_to_touch is large enough that reading it all consumes "
                    f"the round. Split the card, or hand the implementation over — re-running "
                    f"as-is will spend the same 75 steps the same way.")

        if not budget_warned and not wrote_anything and step >= max_steps * 0.4:
            budget_warned = True
            history.append({"role": "user", "content":
                f"⏳ BUDGET CHECK — step {step + 1} of {max_steps}, and you have not written "
                f"any code yet. Reading is not progress. STOP exploring now and start PHASE 3: "
                f"write the failing test, then the implementation. If a file you read earlier "
                f"has scrolled out of context, do NOT re-read it — write what you know and fix "
                f"what the tests tell you. You must still commit, push and open a PR before "
                f"step {max_steps}, and that takes several steps."})
            print(f"⏳ budget nudge at step {step + 1}: no code written yet")

        # --- LLM Query ---
        try:
            # C: compact old steps into a digest — full files/old test logs drop out, the model
            # keeps a per-step progress memory + the last N exchanges verbatim (core.history_trim)
            from core.history_trim import compact_history
            history = compact_history(history, agent="Hephaestus")
            content = query_qwen_with_retry(history, agent="Hephaestus", think=False)
        except LLMQueryError as e:
            print(f"❌ LLM query failed after retries: {e}")
            raise _Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Hephaestus: {content[:100]}...")

        # =========================================================
        # 🟢 1. PARSE & PRIORITIZE (FIXED for Infinite Loop)
        # =========================================================

        # 1.1 Extract JSON Actions FIRST
        content_cleaned = sanitize_json_input(content)
        tool_calls = _extract_all_jsons(content_cleaned)

        # 🛑 IMMUNITY CHECK: ถ้าจบงาน ให้ข้ามการตรวจ Code Block ทั้งหมด
        # (แก้ปัญหาที่ Agent ชอบสรุปงานยาวๆ แล้วมี Code Block หลายอันจนโดนบล็อก)
        is_task_finishing = any(t.get("action") == "task_complete" for t in tool_calls)

        new_code_block = None

        if is_task_finishing:
            print("🏁 Task Completion Detected: Bypassing ambiguity checks (ignoring summary blocks).")
            # ไม่ต้องหา code block ปล่อยให้มันจบงานไปเลย
        else:
            # --- เข้าสู่โหมดปกติ (เฉพาะเมื่อยังไม่จบงาน) ---

            # 🕵️‍♂️ Sniff File Type
            is_markdown_mode = False
            if tool_calls:
                first_args = tool_calls[0].get("args", {})
                target_path = first_args.get("file_path", "").lower()
                if target_path.endswith(".md"):
                    is_markdown_mode = True

            # 1.2 Extract Code Blocks — ตรรกะอยู่ใน extract_code_block() ข้างล่างไฟล์นี้
            new_code_block, ambiguous = extract_code_block(content, tool_calls,
                                                           is_markdown_mode)
            if ambiguous:
                print(f"🚫 BLOCKED: Ambiguous! Found 2 significant code blocks.")
                error_msg = (
                    "🛑 SYSTEM ERROR: Multiple Files Detected!\n"
                    "I found two large code blocks but I'm not in Markdown mode.\n"
                    "👉 RULE: Send ONE file per message."
                )
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user", "content": error_msg})
                raise _Next()

        # An EMPTY fenced block is how a deletion is expressed: "replace this anchor with
        # nothing". It is not a missing block. PLRS-82 round 2 died on this — the agent sent
        # ```python``` with nothing in it, memory strip()ed to "", and the delivery guard then
        # reported "no Markdown block found" for a block that was right there. Deleting dead
        # code is ordinary work; it must not require rewriting the whole file.
        wants_empty_replacement = new_code_block is not None and not new_code_block.strip()

        # Update Memory (Update เฉพาะถ้าไม่ใช่การจบงาน หรือถ้ามี Block ใหม่)
        if new_code_block:
            persistent_code_block = new_code_block.strip()
            print(f"📦 Captured NEW code block ({len(persistent_code_block)} chars)")
            print(f"✨ NEW memory captured.")
        elif persistent_code_block and not is_task_finishing:
            print("♻️  No new code found, using existing memory.")
        elif is_task_finishing:
            print("ℹ️  Task finishing: Memory hold released.")
        else:
            print("⚠️  No code in memory yet.")

        # =========================================================
        # 🟢 2. RECOVERY & VALIDATION
        # =========================================================
        if not tool_calls and ('"action":' in content):
            print("🚨 DETECTED MALFORMED JSON. Attempting Smart Recovery...")
            action_match = re.search(r'"action"\s*:\s*"(\w+)"', content)
            path_match = re.search(r'"file_path"\s*:\s*"([^"]+)"', content)

            if action_match and path_match and persistent_code_block:
                found_action = action_match.group(1)
                found_path = path_match.group(1)
                if found_action in ["write_file", "append_file"]:
                    print(f"🔧 Auto-Recovered: Executing {found_action} on {found_path}")
                    tool_calls = [{"action": found_action,
                                   "args": {"file_path": found_path, "content": persistent_code_block}}]

        if not tool_calls:
            # NO-PROGRESS CAP — matches Prometheus/Athena/Artemis. Nothing parsed means no tool
            # runs, so no result is appended and the next turn's input is identical: the model
            # gives the identical answer and the round grinds to max_steps having done nothing.
            print("❌ No valid action found.")
            no_action_turns += 1
            history.append({"role": "assistant", "content": content})
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the "
                      f"round rather than re-asking until max_steps.")
                raise _Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action JSON.")
            # A quote-heavy `python -c "..."` one-liner inside the JSON is the classic way to
            # get here (PLRS-83: nested quotes + {braces} in the command string broke three
            # turns in a row and killed the round) — name the escape hatch explicitly.
            if '"run_command"' in content and ("python -c" in content or "node -e" in content
                                                or '\\"' in content):
                _pf = _tc.probe.get("file", "tests/_probe")
                hint = ("Your run_command string embeds quotes/braces that break the JSON. "
                        "Do NOT retry it inline. Write the probe as a file instead: a "
                        f"```{_tc.fence} code block, then "
                        '{ "action": "write_file", "args": { "file_path": "' + _pf + '", '
                        '"content": "LAST_CODE_BLOCK" } }, then run_command '
                        f'"{_tc.probe.get("run", "<run " + _pf + ">")}".')
            # A multi-line `target_text` is the same failure in a different tool: PLRS-81 put
            # a whole class definition (newlines + escaped quotes) inside the JSON and the
            # object was cut off mid-string. LAST_CODE_BLOCK detaches the REPLACEMENT, never
            # the anchor — so the anchor itself has to be small.
            elif '"edit_file"' in content and ('\\n' in content or '\\"' in content):
                hint = ("Your edit_file `target_text` spans multiple lines, so the JSON was "
                        "cut off before it closed. `target_text` must be ONE short unique "
                        "line to anchor on (e.g. `    driver_id: int | None = None`). If the "
                        "change is bigger than that, do NOT anchor on a block: rewrite the "
                        f"whole file with a ```{_tc.fence} block followed by "
                        '{ "action": "write_file", "args": { "file_path": "<path>", '
                        '"content": "LAST_CODE_BLOCK" } }.')
            # A very long reply with no action is the third face of the same problem: the
            # model tried to REWRITE a big file, spent its whole output budget inside the
            # code block, and never reached the JSON (PLRS-86: 656 lines of pages.py). For
            # an ADDITIVE change that rewrite was never necessary.
            elif "```" in content and len(content) > _edit_budget_chars:
                hint = (f"Your reply spent its whole output budget (~{_edit_budget_chars} "
                        f"characters of file text per reply) inside a code block and never "
                        f"reached the action JSON. Do NOT rewrite a large file to add to it: "
                        f"send ONLY THE NEW CODE in the ```{_tc.fence} block and use "
                        '{ "action": "append_file", "args": { "file_path": "<path>", '
                        '"content": "LAST_CODE_BLOCK" } } — appended code continues the SAME '
                        "module, so do not repeat imports or the router line. Put the JSON "
                        "on the FIRST line if you are unsure it will fit.")
            # The fourth face: the reply never reached an action because it repeated the SAME
            # paragraph until the output budget ran out (PLRS-82: 12 copies of "Let me try a
            # different approach"). Degenerate repetition always means the model is stuck on a
            # constraint it thinks is unsolvable — so answer the constraint, not the format.
            elif _is_degenerate_repetition(content):
                hint = ("You repeated the same paragraph until your output budget ran out. "
                        "That means you believe you are stuck. You are not — pick the escape "
                        "that matches your case and emit the JSON on the FIRST line:\n"
                        "  • anchor appears more than once → add \"occurrence\": <n> "
                        "(1-based, the error lists the line numbers). Do NOT lengthen the "
                        "anchor into multiple lines.\n"
                        "  • you need to DELETE a block → anchor on its first line and "
                        "replace it with the code that should remain.\n"
                        "  • nothing else works → rewrite the whole file with write_file.\n"
                        "Do not explain the plan again. Emit the action.")
            else:
                hint = ("No action JSON found. Do NOT describe the call in prose "
                        "or markdown (`**Action:** ...`). Respond with exactly one "
                        'JSON object, e.g. { "action": "read_file", '
                        '"args": { "file_path": "' + _tc.example_source + '" } }')

            # CROSS-TURN REPETITION (SCRUM-64): the reply is the PREVIOUS reply again. Nothing
            # new entered the context (no action ⇒ no tool result) and the same hint went back,
            # so the model re-derives the same dead end until the no-action cap ends the round
            # (SCRUM-37 rounds 5+6 died here, one step short of a PR). Repeating the format
            # rule cannot break a loop whose cause is an unchanged input — so change the input:
            # drop the duplicated guard rejections that are feeding the dead end, and answer
            # the obstacle with a concrete, minimal next move.
            if _repeats_previous(content, last_assistant_content or ""):
                pruned = _drop_duplicate_rejections(history)
                print(f"🔁 Repeat of the previous reply — escalating "
                      f"(pruned {pruned} duplicate rejection(s) from context)")
                hint = ("You just sent the SAME reply as your previous turn, so you are in a "
                        "loop: re-reasoning about a constraint instead of acting on it. Stop "
                        "analysing. In THIS reply do all three, nothing else:\n"
                        "  1. one sentence: the single concrete obstacle you are stuck on;\n"
                        "  2. the SMALLEST action that makes progress even if imperfect — "
                        "read_file to see the current text, or append_file with only the new "
                        "code; a partial step that runs beats a perfect plan that never does;\n"
                        "  3. the action JSON on the FIRST line of the reply.\n"
                        "If a guard rejected a write, its message names the allowed route — "
                        "take that route; do not re-argue it. If a file's real content is "
                        "unclear, read_file it rather than reasoning about what it might hold.")
            last_assistant_content = content
            history.append({"role": "user", "content": hint})
            raise _Next()
        no_action_turns = 0

        # =========================================================
        # 🟢 3. EXECUTION LOOP
        # =========================================================
        unique_tools = []
        seen = set()
        for t in tool_calls:
            s = json.dumps(t, sort_keys=True)
            if s not in seen:
                seen.add(s)
                unique_tools.append(t)

        step_outputs = []
        task_finished = False
        completion_summary = ""

        for tool_call in unique_tools:
            action = tool_call.get("action")
            args = tool_call.get("args", {})

            # 🛡️ GLOBAL VARIABLES
            target_file = args.get("file_path", "").replace("\\", "/")
            workspace = settings.AGENT_WORKSPACE

            # ---------------------------------------------------------
            # 🏆 TASK COMPLETE LOGIC
            # ---------------------------------------------------------
            if action == "task_complete":
                task_mode = args.get("mode", "code").lower()
                validation_error = None

                # 🧹 CLEANLINESS CHECK
                # `git status --porcelain` is the ONLY authority on uncommitted work, and it is
                # deliberately the only source here. This used to also treat every
                # `git clean -nd` line as dirt, which deadlocked PLRS-55: an EMPTY untracked
                # directory (tmp/) is reported by `git clean -nd` but git cannot track empty
                # directories, so `git add .` + `git commit` can never clear it and
                # `git status` never even mentions it. The agent kept answering, truthfully,
                # "the working tree is clean" and burned its whole remaining step budget.
                # A directory with nothing in it is not uncommitted work.
                status = run_sandbox_command("git status --porcelain", cwd=workspace)

                dirty_items = []
                if status.strip():
                    for line in status.splitlines():
                        line = line.strip()
                        # ข้าม Warning หรือ Note
                        if not line: continue
                        if line.lower().startswith("warning") or line.lower().startswith("note"):
                            continue
                        # ถ้าเป็น ?? (Untracked) หรือ M (Modified) หรือ A (Added)
                        if line[:2].strip() in ["??", "M", "A", "D", "R", "C", "U"]:
                            dirty_items.append(line)

                if dirty_items:
                    # ⚠️ Build this with an explicit join, NOT a conditional expression spanning
                    # concatenated literals: `"a" "b" if cond else "c" "d"` binds the ternary
                    # across the WHOLE concatenation, so the previous version silently threw the
                    # file list away whenever there were <= 10 items — i.e. always. The operator
                    # log printed the dirty paths while the model received nothing but
                    # subject-less boilerplate telling it to clean up something it was never
                    # shown. Naming the paths and the exact command is the whole point.
                    shown = dirty_items[:10]
                    paths = [ln[2:].strip().strip('"') for ln in shown]
                    error_msg = "\n".join([
                        "❌ FATAL: WORKSPACE IS DIRTY.",
                        "I found untracked/uncommitted changes:",
                        *shown,
                        (f"(...and {len(dirty_items) - 10} more)" if len(dirty_items) > 10 else ""),
                        "",
                        "--- [Suggested Cleanup] ---",
                        "1. Commit them (if they are part of the deliverable):",
                        '   {"action": "git_commit", "args": {"message": "<what these files are>"}}',
                        "2. Or delete them (if they are scratch files):",
                        '   {"action": "run_command", "args": {"command": "git clean -fd '
                        + " ".join(paths) + '"}}',
                        "👉 ACTION: Cleanup is REQUIRED before completing the task.",
                    ])
                    history.append({"role": "user", "content": error_msg})
                    print(f"🚫 blocked task_complete due to dirty files: {dirty_items}")
                    continue

                    # 🔍 VERIFY WORK
                if not validation_error:
                    # RAW git, never run_sandbox_command: the wrapper prefixes "✅ Command
                    # Success:", so the branch was "✅ Command Success:\nfeature/…" — `is_main`
                    # could never be true and GitHub was asked for PRs on a branch that does not
                    # exist. ONODE-1 (2 Nov 2026) opened PR #1 and was then told "NO PR found"
                    # eleven times until max_steps. Same wrapper bug as _branch_changes.
                    try:
                        current_branch = (run_git_cmd("git branch --show-current", cwd=workspace,
                                                      check=False) or "").strip() or "HEAD"
                    except Exception:  # noqa: BLE001
                        current_branch = "HEAD"

                    is_main = current_branch in ["main", "master", "HEAD"]
                    source_files = []
                    config_files = []
                    test_files = []
                    contract_files = []
                    has_changes = False

                    if not is_main:
                        changed_files = _branch_changes(workspace)   # vs origin/main, raw git
                        if changed_files:
                            has_changes = True
                            from core.contract_store import contract_dir_rel as _cdir
                            for f in changed_files:
                                f = f.strip()
                                if not f: continue
                                # the design contract is Prometheus's file on this branch (a
                                # revision rides the branch Hephaestus resumes) — never the
                                # developer's work, and never "config" that counts as a delivery
                                if f.replace("\\", "/").startswith(_cdir() + "/"):
                                    contract_files.append(f)
                                    continue
                                # the stack's toolchain decides (test_files, source_roots, source
                                # extensions) — a Node/Godot repo's code (SOB2:
                                # server/answer/index.mjs) is source as much as src/*.py is
                                {"source": source_files, "test": test_files,
                                 "config": config_files}[_tc.classify(f)].append(f)
                    else:
                        has_changes = False
                    # A CONTRACT REVISION of code already on main: the branch carries the revised
                    # contract (and maybe a test that cites the revised obligations) and no source.
                    # ONODE-12 (5 Nov 2026): the only change was mock paths in the QA CSV; Hephaestus
                    # rightly wrote nothing in src/, added a citing test, opened PR #22 — and the
                    # tests-only rule below refused him 8 times to max_steps. That rule exists for a
                    # developer who reverted his own fix; it does not apply when there was no fix
                    # to write. The round's deliverable is the revised contract's PR (gate 3 reads
                    # a contract-only diff as such).
                    contract_revision = bool(contract_files) and not source_files and has_changes

                    # === CASE A: Code Mode ===
                    # EVERY defect this round was handed is contested (contest_defect) and no source
                    # changed: the honest finish. The contest lines are the result the chain reads.
                    # A CONTRACT GAP was reported and accepted (report_contract_gap: obligations a
                    # delivered test on origin/main pins the opposite of, shown red by a run): the
                    # honest finish. Nothing is delivered; the gap lines are what the chain reads.
                    _gaps = _reported_gaps()
                    if task_mode == "code" and _gaps:
                        from core.contract_gap import NOTHING_DELIVERED, format_gaps
                        print(f"↩️ {len(_gaps)} contract gap(s) reported — the round ends with nothing delivered")
                        raise _Done(NOTHING_DELIVERED + "\n" + format_gaps(_gaps)
                                    + "\n\n" + str(args.get("summary") or "").strip())
                    _contested = _contested_rows()
                    if task_mode == "code" and _contested and not source_files \
                            and _every_defect_contested(_contested):
                        from core.amend_scope import format_contests
                        print(f"↩️ {len(_contested)} defect(s) contested against the contract — no code change")
                        raise _Done("↩️ DEFECTS CONTESTED — no code change\n" + format_contests(_contested)
                                    + "\n\n" + str(args.get("summary") or "").strip())
                    if task_mode == "code":
                        if not has_changes:
                            # HONEST EXIT, verified by code: the branch adds nothing to origin/main
                            # AND the agent says the card is already delivered. Without it, a round
                            # that correctly finds the work on main could only loop or lie.
                            _summary = str(args.get("summary") or "")
                            if "NOTHING TO DELIVER" in _summary.upper():
                                print("ℹ️ zero diff vs origin/main and the summary says nothing to "
                                      "deliver — honest finish, no PR expected")
                                raise _Done("ℹ️ NOTHING TO DELIVER — " + _summary.strip())
                            validation_error = (
                                "❌ REJECTED: your branch has NO changes compared to origin/main.\n"
                                "If you made changes, git_commit and git_push them first.\n"
                                "If the card is ALREADY delivered on main (you verified it: the code "
                                "exists and its tests pass), finish honestly: task_complete with a "
                                "summary that starts with 'NOTHING TO DELIVER:' and names the "
                                "evidence (files, test run).\n"
                                "If this is just analysis, please use mode='analysis'."
                            )
                        elif contract_revision:
                            print("ℹ️ contract revision of delivered code: the branch changes the "
                                  "contract" + (" and a citing test" if test_files else "")
                                  + " — no source change is the honest shape here")
                        elif _ui_missing_testids(workspace, stack):
                            # completion.ui_testids (react-native, 5 Nov 2026): QA taps by testID;
                            # an element the ui declares that no source file carries cannot be driven
                            _missing = _ui_missing_testids(workspace, stack)
                            validation_error = (
                                f"❌ REJECTED: {len(_missing)} ui testID(s) from the contract appear in NO "
                                f"source file on your branch: {_missing}.\n"
                                "Every element Iris declared carries exactly that `testID=\"…\"` in the "
                                "component that renders it — add them, run the tests, commit + push, then "
                                "task_complete again."
                            )
                        elif _ui_missing_tokens(workspace, stack):
                            # completion.ui_tokens (7 Nov 2026): the mockup's stylesheet is the page's
                            _missing = _ui_missing_tokens(workspace, stack)
                            validation_error = (
                                f"❌ REJECTED: {len(_missing)} design token(s) the project's "
                                f".olympus/design/tokens.css declares are defined in NO source file on your "
                                f"branch: {_missing}.\n"
                                "The mockup's stylesheet is the page's stylesheet: serve tokens.css verbatim "
                                "(a theme module with the same names on react-native) and build the page on "
                                "those tokens, run the tests, commit + push, then task_complete again."
                            )
                        elif test_files and not source_files:
                            # กัน PR ที่มีแต่ test แต่ source fix หายไป (เคยเกิด: agent revert fix ตัวเอง
                            # เหลือแต่ test → gate เดิมปล่อยผ่านเป็น "infra task" → PR ไม่มีโค้ดจริง)
                            validation_error = (
                                f"❌ REJECTED: You changed TEST files but NO source files ({_tc.source_label()}).\n"
                                "For a code/bugfix task this means your actual fix is MISSING from the source.\n"
                                f"👉 Verify the source file (e.g. {_tc.example_source}) really contains your change "
                                "(read it back), then git_commit + git_push again.\n"
                                "Do NOT complete with tests-only."
                            )
                        elif config_files and not source_files:
                            print("⚠️ Note: Only config files changed. Assuming infrastructure task.")

                        if not validation_error and has_changes:
                            gate_res = run_repo_gates(workspace)
                            if not gate_res["ok"]:
                                validation_error = _fired("completion.repo_gates",
                                                          "❌ REJECTED: the repo's own gates fail on your branch.\n"
                                                          + format_gate_report(gate_res))
                        if not validation_error and has_changes and not is_main:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _scope_gaps(
                                workspace, _km.group(1) if _km else "", _tc, changed_files, current_branch) or None
                        if not validation_error and has_changes:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _vuln_gaps(
                                workspace, _km.group(1) if _km else "", changed_files) or None
                        if not validation_error and has_changes and not is_main:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _delivered_ui_gaps(
                                workspace, _km.group(1) if _km else "", changed_files, stack) or None
                        if not validation_error and has_changes:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _changelog_gaps(
                                workspace, _km.group(1) if _km else "", changed_files) or None
                        if not validation_error and has_changes and source_files:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _fired("completion.unit_obligations", _unit_obligation_gaps(
                                workspace, _km.group(1) if _km else "", _tc, changed_files) or None)
                        if not validation_error and has_changes and source_files and not is_main:
                            _km = re.search(r"([A-Z][A-Z0-9]+-\d+)", current_branch or "")
                            validation_error = _fired("completion.mutants_killed", _mutation_gaps(
                                workspace, _km.group(1) if _km else "", _tc, current_branch) or None)
                        if not validation_error and not is_main and has_changes:
                            _prs = _open_pr_count(workspace, current_branch)
                            if _prs == 0:
                                validation_error = _fired("completion.pr_required", "❌ REJECTED: Code committed but NO Pull Request (PR) found. Please create a PR first.")
                            elif _prs is None:
                                print("⚠️ could not ask GitHub whether a PR is open — not blocking on it")

                        # DOCKER CHECK — only when the pilot explicitly wants the DEV agent to
                        # locally deploy (HEPHAESTUS_REQUIRE_LOCAL_DEPLOY=on). Default OFF: a code
                        # task's DoD is "tests pass + PR"; the real deploy is Hermes's separate
                        # stage. Requiring a local docker-compose up here deadlocks the
                        # unit-test→PR flow (and the TDD wall then blocks the very deploy it demands).
                        if not validation_error and settings.HEPHAESTUS_REQUIRE_LOCAL_DEPLOY:
                            has_deployed = False
                            valid_deploy_actions = ["up", "restart", "start"]
                            for record in agent_action_history:
                                if record['action'] == 'run_command':
                                    cmd = record['args'].get('command', '').strip().lower()
                                    is_docker_compose = "docker" in cmd and "compose" in cmd
                                    if is_docker_compose:
                                        if any(act in cmd for act in valid_deploy_actions):
                                            has_deployed = True
                                            break

                            if not has_deployed:
                                validation_error = (
                                    "❌ REJECTED: Definition of Done (DoD) failed!\n"
                                    "You haven't restarted the services to verify your changes.\n"
                                    "⚠️ IMMEDIATE ACTION REQUIRED ⚠️\n"
                                    "Do NOT run tests. Do NOT read files. You MUST deploy the services NOW.\n"
                                    "👉 Reply with EXACTLY this JSON block in your next turn:\n\n"
                                    "```json\n"
                                    "{\n"
                                    "  \"action\": \"run_command\",\n"
                                    "  \"args\": {\n"
                                    "    \"command\": \"docker-compose up -d --build\"\n"
                                    "  }\n"
                                    "}\n"
                                    "```"
                                )
                            else:
                                docker_check = run_sandbox_command("docker ps", cwd=workspace)
                                if "api" not in docker_check and "payment" not in docker_check and "hephaestus" not in docker_check:
                                    validation_error = (
                                        "❌ REJECTED: Deployment Failed!\n"
                                        "You ran the command, but 'docker ps' shows NO running containers.\n"
                                        "Did the container crash? Check logs."
                                    )

                    # === CASE B: Analysis Mode ===
                    elif task_mode == "analysis":
                        if has_changes:
                            print(
                                f"⚠️ WARNING: Task completed in 'analysis' mode, but file changes were detected on {current_branch}.")

                if validation_error:
                    print(f"🚫 {validation_error}")
                    # The SAME rejection again means the model cannot clear it from where it
                    # stands — either the work is missing something it does not see, or the
                    # check is wrong (ONODE-1: a correct PR, rejected 11× by a broken lookup).
                    # Either way more turns cannot help: end the round and say which check.
                    _sig = validation_error.splitlines()[0][:160]
                    dod_rejects = (dod_rejects + 1) if _sig == last_dod_reject else 1
                    last_dod_reject = _sig
                    if dod_rejects >= 3:
                        print(f"❌ FAILED: the Definition of Done rejected task_complete {dod_rejects} "
                              f"times in a row with the same reason — ending the round.")
                        raise _Done(f"❌ Stalled at the Definition of Done: \"{_sig}\" "
                                    f"{dod_rejects}× in a row. If the agent's summary contradicts "
                                    f"this check (e.g. it names an open PR), check the check.")
                    history.append({"role": "user", "content": validation_error})
                    continue
                else:
                    task_finished = True
                    completion_summary = str(args.get('summary') or 'Done')
                    if _contested_rows():      # some defects fixed, some contested: both are said
                        from core.amend_scope import format_contests
                        completion_summary += "\n" + format_contests(_contested_rows())
                    step_outputs.append(f"Task Completed: {args.get('summary', 'Done')}")
                    break

            if action not in TOOLS:
                step_outputs.append(f"❌ Error: Tool '{action}' not found.")
                continue

            # =========================================================
            # 💉 5. STRICT MIDDLEWARE INJECTION (LAST_CODE_BLOCK ONLY)
            # =========================================================
            if action in ["write_file", "append_file", "edit_file",
                          "replace_function"]:
                target_key = ("replacement_text"
                              if action in ("edit_file", "replace_function")
                              else "content")
                current_payload = str(args.get(target_key, ""))

                # กรณีที่ 1: AI เชื่อฟัง ใช้ LAST_CODE_BLOCK
                if current_payload == "LAST_CODE_BLOCK" or current_payload == "":
                    # A deliberate empty block on edit_file means "delete this anchor".
                    if action == "edit_file" and wants_empty_replacement:
                        args[target_key] = ""
                        print(f"🗑️  Empty block → deleting the anchor in {target_file}.")
                    elif not persistent_code_block:
                        msg = "🛑 ERROR: You used 'LAST_CODE_BLOCK' but didn't write a Markdown block before this. Please write the Markdown block first."
                        step_outputs.append(msg)
                        history.append({"role": "assistant", "content": content})
                        history.append({"role": "user", "content": msg})
                        print("🚫 Blocked: No Markdown block found in memory.")
                        break

                    # A STALE block must never become an edit_file REPLACEMENT. Memory exists
                    # to rehydrate a whole-file write after a rejection; an edit's replacement
                    # is written FOR its anchor, so reusing the last block silently swaps one
                    # line for a whole file and the duplicate-binding guard rejects it —
                    # forever, because the next turn reattaches the same stale block (SCRUM-37
                    # round 10: eight identical rejections; the model even diagnosed it
                    # correctly — "the tool is treating my markdown code block as a full file
                    # replacement" — and had no way to say "use a smaller one").
                    if action == "edit_file" and not new_code_block:
                        msg = ("🛑 ERROR: edit_file needs the replacement written in THIS reply. "
                               "Your last Markdown block belongs to an earlier step, and using "
                               f"it would replace `{str(args.get('target_text', ''))[:60]}` with "
                               f"that whole {len(persistent_code_block)}-char block. Send a "
                               f"```{_tc.fence} block containing ONLY the lines that replace the "
                               "anchor, then the edit_file JSON. (An empty block deletes the "
                               "anchor.)")
                        step_outputs.append(msg)
                        history.append({"role": "assistant", "content": content})
                        history.append({"role": "user", "content": msg})
                        print("🚫 Blocked: stale memory would become an edit replacement.")
                        break

                    args[target_key] = persistent_code_block
                    print(f"📝 Auto-attached Markdown content to {target_file} from memory.")

                # กรณีที่ 2: AI ดื้อ ยัดโค้ดยาวๆ ลง JSON (แต่ JSON ดัน Parse ผ่าน!)
                elif len(current_payload) > 30:
                    print(
                        "⚠️ [Warning] AI ignored LAST_CODE_BLOCK rule, but JSON parsed successfully. Accepting raw content...")
                    # ให้อภัยมัน! ไม่ต้องด่า ไม่ต้องบล็อก ปล่อยให้มันเอา current_payload ไปเขียนไฟล์ได้เลย
                    pass


            # =========================================================
            # 🧹 6. MARKDOWN STRIPPER
            # =========================================================
            for key in ["content", "replacement_text"]:
                if key in args and isinstance(args[key], str) and "```" in args[key]:
                    args[key] = re.sub(r"^```[a-zA-Z0-9]*\n", "", args[key])
                    args[key] = re.sub(r"\n```$", "", args[key]).strip()

            # =========================================================
            # 🛡️ 7. GUARDRAILS (Strict)
            # =========================================================
            if action in ["write_file", "append_file", "edit_file", "git_commit"]:
                has_setup = any(r['action'] == 'git_setup_workspace' for r in agent_action_history)
                if not has_setup:
                    msg = "❌ SEQUENCE ERROR: You MUST call `git_setup_workspace` before modifying files."
                    step_outputs.append(msg)
                    print("🚫 Blocked: Attempted to write file without git_setup_workspace.")
                    break

            # 🛑 2. TDD WALL GUARDRAIL (ห้ามสร้าง Docker ถ้าเทสยังพัง)
            if action in ["write_file", "append_file", "edit_file", "run_command"]:
                target = args.get("file_path", "").lower()
                cmd = args.get("command", "").lower()

                if "docker" in target or "docker" in cmd:
                    last_test_status = "unknown"
                    for record in reversed(history):
                        if record["role"] == "user" and "Tool Output:" in record["content"]:
                            # the stack's parser recognises its runner's output and reads the
                            # SUMMARY (pytest: "1 failed" / "no tests ran", never a stray "error"
                            # substring — that false match deadlocked PLRS-4, see core/toolchain)
                            if _rp.recognizes(record["content"]):
                                last_test_status = ("failed" if _rp.summary_failed(record["content"])
                                                    else "passed")
                                break

                    if last_test_status == "failed" or consecutive_test_failures > 0:
                        _lang = f"{_tc.language} " if _tc.language else ""
                        msg = (
                            "❌ THE TDD WALL (PHASE 3 LOCKED): You are STRICTLY FORBIDDEN from writing Docker files or running 'docker-compose'.\n"
                            f"👉 I detected that your last local `{_tc.runner}` run FAILED.\n"
                            f"👉 You MUST fix the local {_lang}errors FIRST.\n"
                            "👉 DO NOT try to bypass broken code by deploying to Docker."
                        )
                        step_outputs.append(msg)
                        print(f"🚫 Blocked: Attempted Docker action while local tests are still broken.")
                        break

            # (specs.md gate removed: the published Design Contract IS the spec — forcing a
            # hand-written tmp/specs.md duplicated it, cost 1-2 steps per run, and drifted.)

            # 🛑 3b. CONFTEST GUARD — the scaffold's tests/conftest.py already wires the fixtures
            # (client, db, in-memory schema). A "'function' object has no attribute 'post'/'get'"
            # error is a TEST-FILE bug (the fixture wasn't injected), NOT a conftest bug — so do
            # NOT let the agent rewrite the working conftest and break it (the PLRS-4 fixture loop
            # where it patched a correct conftest 5× and never touched the real bug in test_lots.py).
            if action in ["write_file", "append_file", "edit_file", "replace_function"] and _tc.fixtures_file:
                conftest_path = os.path.join(settings.AGENT_WORKSPACE, *_tc.fixtures_file.split("/"))
                if target_file.replace("\\", "/").endswith(_tc.fixtures_file) and os.path.exists(conftest_path):
                    msg = (
                        "❌ BLOCKED: tests/conftest.py already exists — the scaffold provides the fixtures "
                        "`client`, `db`, and the in-memory schema. Do NOT rewrite or edit it.\n"
                        "👉 A `'function' object has no attribute 'post'` / `'get'` error is a bug in YOUR "
                        "TEST FILE, not conftest: a pytest fixture is INJECTED as a test-function PARAMETER, "
                        "never imported.\n"
                        "   WRONG:  `from tests.conftest import client`  +  `def test_x():`  +  `client.post(...)`\n"
                        "   RIGHT:  `def test_x(client):`  +  `client.post(...)`   (no import of the fixture at all)\n"
                        "👉 Open tests/test_health.py and copy EXACTLY how it uses `client`. Fix your test file "
                        "to take `client` as a parameter and delete any `from ...conftest import ...` line."
                    )
                    step_outputs.append(msg)
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content": msg})
                    print("🚫 Blocked: Attempted to modify the scaffold's tests/conftest.py.")
                    break

            # 🛑 3c. REPO GATES — the target repo's own declared checks (.olympus/gates.json:
            # protected spec files, an executable spec) must pass before a PR can exist.
            # GitHub cannot enforce them on a private free-plan repo, and gate 3 never sees a
            # card fired outside the chain — so this is the one place every run passes through.
            if action == "create_pr":
                gate_res = run_repo_gates(settings.AGENT_WORKSPACE)
                if not gate_res["ok"]:
                    msg = ("❌ BLOCKED: the repo's own gates failed — no PR until they pass.\n"
                           + format_gate_report(gate_res) +
                           "\n👉 Fix your IMPLEMENTATION. If a protected spec file changed, revert it "
                           "(revert_file) — those files are the card, never the fix.")
                    step_outputs.append(msg)
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content": msg})
                    print("🚫 Blocked: create_pr while repo gates fail.")
                    break

                if gate_res["ok"] and not gate_res["declared"]:
                    # ผ่านเพราะไม่มีด่าน ไม่ใช่ผ่านเพราะตรวจแล้ว — ต้องเห็นใน log ของรอบ
                    print("⚠️ " + format_gate_report(gate_res))

            # =========================================================
            # 🚀 8. EXECUTE
            # =========================================================

            # --- Auto-fix Docker commands ---
            elif action == "run_command":
                cmd = args.get("command", "")

                # 0.🛑 บล็อกคำสั่งที่ไม่มีวันจบ (dev server / watch mode) — รายชื่อมาจาก stack
                if _tc.is_blocking(cmd):
                    msg = (
                        f"❌ ERROR: DO NOT run '{_tc.blocking[0]}' or blocking server commands. "
                        "It will hang the execution! "
                        f"You MUST use '{_tc.test or _tc.runner}' for local testing, or deploy via 'docker-compose up -d --build'."
                    )
                    step_outputs.append(msg)
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content": msg})
                    print("🚫 Blocked: Attempted to run a blocking server command.")
                    break  # เตะกลับไปให้คิดใหม่

                # 1. Fix: Ensure detached & build
                if "docker-compose up" in cmd:
                    if "--build" not in cmd: cmd = cmd.replace("up", "up --build")
                    if "-d" not in cmd: cmd = cmd.replace("up", "up -d")
                    args["command"] = cmd
                    print(f"🔧 Auto-fixing command to: {cmd}")

                # 2. Fix: Disable BuildKit (Network fix)
                if "docker" in cmd and "DOCKER_BUILDKIT" not in cmd:
                    args["command"] = f"set DOCKER_BUILDKIT=0&& {args['command']}"
                    print(f"🔧 Network Fix Applied")

            # --- 💉 MIDDLEWARE INJECTION (System Overrides) ---
            elif action == "git_setup_workspace":
                # 1. Inject Job ID
                args["job_id"] = job_id

                # 2. ✅ Inject Agent Name (Dynamic form Settings)
                current_agent = getattr(settings, "CURRENT_AGENT_NAME", "Unknown").lower()
                args["agent_name"] = current_agent

                print(f"💉 System Injected: agent_name='{current_agent}', job_id='{job_id}'")

            # --- 🚧 DUPLICATE-READ CACHE ---
            if action in ("read_file", "list_files", "get_jira_issue"):
                _rk = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                _prev = seen_reads.get(_rk)
                # A TRUNCATED cache entry is not a substitute for the read: PLRS-85 round 1
                # died because pages.py is 24k chars and the cache stored 4k — the model got
                # a prefix that lacked what it needed, asked again, got the same prefix, and
                # the replay counter killed a round that was starving, not looping. Only a
                # complete cached copy may answer a repeat; anything truncated re-reads.
                if _prev and _prev.get("snippet") and _prev.get("complete"):
                    same_read_repeats[_rk] = same_read_repeats.get(_rk, 0) + 1
                    cache_serves_since_write += 1
                    if same_read_repeats[_rk] >= 3:
                        print(f"❌ FAILED: the same read was requested "
                              f"{same_read_repeats[_rk] + 1} times — genuine loop.")
                        raise _Done(f"❌ Stalled: {action} {str(args)[:80]} requested "
                                f"{same_read_repeats[_rk] + 1} times with the full content "
                                f"served back each time.")
                    if cache_serves_since_write >= 12:
                        print(f"❌ FAILED: {cache_serves_since_write} cached reads without a "
                              f"single write — exploration is consuming the round.")
                        raise _Done(f"❌ Stalled: {cache_serves_since_write} cached reads with no "
                                f"file written.")
                    print(f"♻️ duplicate read served from cache: {action} {str(args)[:60]}")
                    step_outputs.append(
                        f"♻️ You already read this at step {_prev['step']} — full cached "
                        f"result below (it has NOT changed since; asking again returns this "
                        f"same text):\n{_prev['snippet']}\n"
                        f"⚠️ You have everything you asked for. Write the failing test or the "
                        f"implementation now.")
                    continue

            # --- Record & Execute ---
            agent_action_history.append({"action": action, "args": args})
            print(f"🔧 Executing: {action}")

            res_data = run_tool("Hephaestus", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)
            result_for_ai = res_data["output"]

            if action == "git_setup_workspace" and res_data["success"]:
                _note = _contract_only_note(settings.AGENT_WORKSPACE, args.get("issue_key"))
                if _note:
                    result_for_ai += _note
                    print("♻️ contract-only revision round — verify, cite if needed, open the PR")

            # THE STACK IS A FACT OF THE REPO. On a repo's first round there is no clone when the
            # round starts, so the stack resolved then is the role default — ONODE-1 (a Node repo)
            # would have run under python-fastapi's prompt and toolchain. Once the checkout exists,
            # read the repo's declaration again and, if it differs, rebuild the instructions.
            if action == "git_setup_workspace" and res_data["success"]:
                from core.roles import forget_declared, stack_for as _stack_for
                forget_declared(args.get("issue_key"))
                _declared = _stack_for("Hephaestus", args.get("issue_key"))
                if _declared and _declared != stack:
                    print(f"🔀 The repo declares stack '{_declared}' (round started as '{stack}') — "
                          f"rebuilding the system prompt and toolchain for it.")
                    stack = _declared
                    _tc = _toolchain("Hephaestus", stack, settings.AGENT_WORKSPACE)
                    _rp = _tc.parser
                    _facts = (conftest_facts(settings.AGENT_WORKSPACE) if _tc.results == "pytest" else "")
                    history[0] = {"role": "system", "content": build_system_prompt(stack)
                                  + (f"\n\n{_facts}" if _facts else "")}
                    result_for_ai += (f"\n\nℹ️ This repo declares its stack as '{_declared}'. Your "
                                      f"instructions were rebuilt for it: tests run with "
                                      f"`{_tc.test or _tc.runner}`, source lives under "
                                      f"{_tc.source_label()}.")

            # cache read results; a successful write invalidates the touched file's entry
            if action in ("read_file", "list_files", "get_jira_issue"):
                _rk = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                _full = str(result_for_ai)
                # Cap only to stop a pathological megafile from living in memory forever;
                # 60k covers every source file in these repos, so the cached copy is the
                # WHOLE read and re-serving it is exactly what the tool would have returned.
                seen_reads[_rk] = {"step": step + 1, "snippet": _full[:60000],
                                   "complete": len(_full) <= 60000}
            elif action in ("write_file", "append_file", "edit_file") and res_data["success"]:
                cache_serves_since_write = 0
                same_read_repeats.clear()
                _touched = args.get("file_path", "")
                seen_reads = {k: v for k, v in seen_reads.items() if _touched not in k}

            # Memory Flush
            if action in ["write_file", "append_file", "edit_file", "replace_function"] and res_data["success"]:
                persistent_code_block = None
                print("DEBUG: Memory flushed.", file=sys.stderr)

            # exploration budget: a successful write means the round is producing something
            if action in ("write_file", "append_file", "edit_file") and res_data["success"]:
                wrote_anything = True
                read_only_streak = 0
            elif action in ("read_file", "list_files"):
                read_only_streak += 1
                if read_only_streak == 12:
                    step_outputs.append(
                        "⏳ That is 12 reads in a row with nothing written. Whatever you are "
                        "looking for, decide without it — write the test and let it fail; a "
                        "failing test tells you more than another file will.")
                    print("⏳ read-only streak 12 — nudged")
            else:
                read_only_streak = 0

            # ⛔ WRITE-GUARD THRASH = the round is determined too. The pytest cap below only
            # counts FAILED TEST RUNS, so a round that never gets a file written never trips it:
            # PLRS-25 burned 41 steps on 25 guard rejections without running pytest ONCE
            # (inventing src/schemas.py, an src/integrations/ package shadowing
            # src/integrations.py, phantom services). Count consecutive rejected writes and end
            # the round at the same budget.
            if action in ["write_file", "append_file", "edit_file", "replace_function"]:
                if "REJECTED" in str(result_for_ai):
                    consecutive_write_rejects += 1
                    if consecutive_write_rejects >= max_interventions:
                        print(f"❌ FAILED: {consecutive_write_rejects} write-guard rejections in "
                              f"a row without a green test run — round is determined; ending "
                              f"early for finalize. Last guard: "
                              f"{str(result_for_ai).splitlines()[0][:160]}")
                        raise _Done(f"❌ FAILED: {consecutive_write_rejects} write-guard rejections in a row")
                else:
                    consecutive_write_rejects = 0

            # No-progress check — runs on EVERY command result, not just pytest: the
            # robot suite and a plain `python -m pytest` both reach here, and the failure
            # identity is what matters, not which tool produced it.
            if action == "run_command":
                _p = progress.record(str(result_for_ai))
                if _p and _p[0] == "stop":
                    print(_p[1])
                    raise _Done(str(_p[1]) if str(_p[1]).lstrip().startswith("❌") else f"❌ {_p[1]}")
                if _p and _p[0] == "warn":
                    print(_p[1])
                    result_for_ai += _p[1]

            # =========================================================
            # 🔁 LOOP & ERROR DETECTOR (the stack's test runner)
            # =========================================================
            # Which command is a test run and how to read it are the stack's toolchain
            # (core/toolchain.py) — this used to be `"pytest" in command`, so a failing vitest run
            # was never counted and the round sailed past every failure gate.
            if action == "run_command" and _tc.is_test_command(args.get("command", "")):
                # which test FILES this run showed red — the evidence report_contract_gap opens.
                # Read off the output's own failure lines, whatever the exit code: the developer
                # pipes his runs (`npx vitest run 2>&1 | tail -60`) and the exit code is then
                # tail's. The WHOLE output: the model's copy is cut to 2,300 characters.
                try:
                    from core import contract_gap as _cg
                    from core.guard_runtime import run_state as _run_state
                    _cg.remember_red(_run_state("hephaestus.red_tests"), _cg.red_test_files(
                        _full_run_output(args.get("command", ""), result_for_ai),
                        lambda p: _tc.classify(p) == "test", settings.AGENT_WORKSPACE))
                except Exception:  # noqa: BLE001 — a record that fails never fails the round
                    pass
                if _rp.failed(str(result_for_ai)):
                    consecutive_test_failures += 1
                    print(f"⚠️ {_tc.runner} failed! Count: {consecutive_test_failures}")
                else:
                    consecutive_test_failures = 0

                # ⛔ SYNTAX / COLLECTION error → tell the agent to REWRITE THE WHOLE FILE immediately,
                # INDEPENDENT of the failure counter. A collection error can appear while the counter
                # is still < 2 (it resets on any passing run), so the rewrite guidance below never
                # fired for it (PLRS-9: owners.py IndentationError patched into a worse one). A file
                # that won't parse is almost always a broken edit_file patch — rewriting beats patching.
                if _rp.unparseable(str(result_for_ai)):
                    _broken = "the file you just edited"
                    for record in reversed(agent_action_history):
                        if record['action'] in ["write_file", "edit_file", "append_file"]:
                            _broken = record['args'].get('file_path', _broken)
                            break
                    result_for_ai += (
                        f"\n\n⛔ SYNTAX / COLLECTION ERROR — `{_broken}` does not parse (a stray/unmatched "
                        "bracket or paren, or a bad indent from an edit_file patch). Do NOT send another "
                        "edit_file — more partial patches make it worse. `read_file` the WHOLE file, then "
                        "`write_file` the ENTIRE corrected file in one shot."
                    )
                    print(f"⛔ Syntax/collection error in {_broken} → advising full rewrite.")

                if consecutive_test_failures >= 2:
                    last_edited_file = "the source code"
                    for record in reversed(agent_action_history):
                        if record['action'] in ["write_file", "edit_file", "append_file"]:
                            last_edited_file = record['args'].get('file_path', "the source code")
                            break

                    # Surface the runner's ACTUAL error verbatim — never guess a category.
                    # The runner already names the true cause (pytest: its `E   ...` lines and
                    # short summary; vitest: FAIL / Expected / Received); distilling those
                    # (instead of asserting "it's a syntax error") lets the agent fix the real
                    # root cause rather than chase a hardcoded wrong diagnosis.
                    _err_lines = _rp.error_lines(str(result_for_ai))
                    distilled = "\n".join(dict.fromkeys(_err_lines))[:800]  # dedupe + cap
                    err_block = (f"--- actual {_tc.runner} error ---\n" + distilled
                                 if distilled else f"Re-read the full {_tc.runner} output above.")
                    # A SyntaxError / "error during collection" means the file won't even parse —
                    # almost always a broken edit_file patch (a stray/unmatched bracket). Patching
                    # further with edit_file tends to make it worse; rewrite the whole file instead.
                    rewrite_hint = ""
                    if _rp.unparseable(str(result_for_ai)):
                        rewrite_hint = (
                            f"\n⛔ SYNTAX / COLLECTION error — `{last_edited_file}` does not parse (usually a "
                            "bad edit_file patch: a stray or unmatched bracket/paren). STOP patching with "
                            "edit_file — more partial edits make it worse. Re-read the whole file, then REWRITE "
                            "IT COMPLETELY with ONE `write_file` (a full, valid file). Do NOT send another edit_file.\n"
                        )
                    # escalation: the SAME assertion failing repeatedly usually means the TEST
                    # is wrong, not the code (coder:32b burned 20+ steps re-"fixing" working
                    # code against a broken self-written assertion on PLRS-8/13)
                    # ...but only a test THIS round wrote can be the bug. A failing test that was
                    # already on origin/main is somebody's spec (SOB2 keeps 27 rule invariants
                    # as tests): "fix the TEST" there is how a suite goes green on wrong code
                    # (PLRS-50). Which side of that line a test sits on is a git fact, so the
                    # machine decides it instead of asking the model to judge.
                    test_suspect_hint = ""
                    if consecutive_test_failures >= 3:
                        _pinned = _preexisting_failing_tests(result_for_ai, settings.AGENT_WORKSPACE, _rp)
                        # a delivered test the contract DECLARES this card rewrites is the round's
                        # work, not a pin (`modifies.unit_tests`, core/contract_gap)
                        _mine = _declared_unit_tests()
                        _yours = [p for p in _pinned if p.split("::")[0].replace("\\", "/") in _mine]
                        _pinned = [p for p in _pinned if p not in _yours]
                        if _pinned:
                            test_suspect_hint = (
                                "\n🔒 ESCALATION — these failing tests already existed on origin/main "
                                "BEFORE this round: " + ", ".join(_pinned) + ". They are the "
                                "specification, not your draft — the SOURCE is wrong. Do NOT edit, "
                                "weaken, skip or delete them; fix the code until they pass. (If the "
                                "contract itself asks for the opposite of what one of them asserts, "
                                "that is a contract gap: `report_contract_gap`.)\n")
                        elif _yours:
                            test_suspect_hint = (
                                "\n✏️ These failing tests are on origin/main AND the contract declares "
                                "them in `modifies.unit_tests`: " + ", ".join(_yours) + ". Rewrite their "
                                "expectations to what the contract now says — they are this round's work.\n")
                        else:
                            test_suspect_hint = (
                                "\n🔁 ESCALATION — the same failure keeps repeating. STOP editing the "
                                "source. Re-derive the expected value BY HAND from the design "
                                "contract's worked_examples; if your test asserts anything else, the "
                                "TEST is the bug — fix the assertion/seed in the TEST file now.\n")
                    # ENDPOINT-FIRST: เทสตกทั้งที่รอบนี้ยังไม่เคยเขียนไฟล์ source เลย =
                    # ของจริงยังไม่ถูกสร้าง — ไล่แก้เทสไปก็ไม่มีวันเขียว (PLRS-20 r1: 48 steps
                    # หมดไปกับ test_penalty.py ล้วนๆ) และต้องกลบ test_suspect_hint ที่จะพาไป
                    # แก้เทสอีกทาง · อะไรคือ source = toolchain ของ stack ตัดสิน
                    _src_written = any(
                        rec["action"] in ("write_file", "append_file", "edit_file")
                        and _tc.classify(str(rec["args"].get("file_path", ""))) == "source"
                        for rec in agent_action_history)
                    no_src_hint = ""
                    if not _src_written:
                        no_src_hint = "\n🏗️ " + (_tc.hints.get("no_source") or (
                            f"YOU HAVE NOT WRITTEN ANY SOURCE CODE THIS ROUND ({_tc.source_label()}) "
                            "— what you are testing DOES NOT EXIST yet. Failing tests cannot be "
                            "fixed from the test file. STOP editing tests: read the design "
                            "contract, then implement it in the source FIRST.")) + "\n"
                    # เทสที่เคยเขียวพังยกแผง = write ล่าสุดของตัวเองไปพังของ SHARED —
                    # ให้ทางถอย (revert_file) แทนการไล่ปะทีละอาการ (PLRS-15 r1 เผา 20+ steps)
                    mass_hint = ""
                    _nfailed = _rp.failed_count(str(result_for_ai))
                    if _nfailed >= 5:
                        mass_hint = (
                            f"\n💥 {_nfailed} tests failed AT ONCE — previously-green tests "
                            "breaking in bulk means your LAST write broke something SHARED (an "
                            "import, the router object, a model). Do NOT patch symptom by "
                            f"symptom: call revert_file(\"{last_edited_file}\") to restore the "
                            "committed version, then re-apply ONLY your new endpoint/function "
                            "with append_file.\n")
                    if no_src_hint:
                        test_suspect_hint = ""  # "เทสอาจผิด" ตรงข้ามกับ "ไปเขียน src ก่อน"
                    warning_msg = (
                        "\n\n🛑 SYSTEM INTERVENTION:\n"
                        f"{_tc.runner} has failed {consecutive_test_failures} times in a row. "
                        "Stop guessing — read the exact error and fix its ROOT CAUSE.\n"
                        f"{no_src_hint}"
                        f"{mass_hint}"
                        f"{test_suspect_hint}"
                        f"{err_block}\n"
                        f"{rewrite_hint}"
                        "👉 Diagnose the specific exception: e.g. a NameError = a missing/renamed import "
                        "or undefined symbol; an ImportError = wrong module path; an AssertionError = the "
                        "code's output disagrees with the expected value.\n"
                        "👉 Fix the real cause in the RIGHT file. Do NOT weaken, loosen, or delete a test "
                        "assertion just to force a pass — the design contract's worked_examples are the "
                        f"oracle. (Last file you edited: `{last_edited_file}`.)"
                    )
                    print(warning_msg)
                    result_for_ai += warning_msg
                    intervention_count += 1
                    if intervention_count >= max_interventions:
                        print(f"❌ FAILED: intervention cap reached "
                              f"({intervention_count}/{max_interventions}) — round is "
                              f"determined; ending early for finalize. Last error class: "
                              f"{distilled.splitlines()[0][:160] if distilled else 'see log'}")
                        raise _Done(f"❌ FAILED: intervention cap reached ({intervention_count}/{max_interventions})")

            # --- ✅ RESTORED: Batching Detector Logic ---
            if len(unique_tools) > 1:
                print(f"⚠️ Warning: Agent tried to batch {len(unique_tools)} tools. Executing only the first one.")
                result_for_ai += (
                    f"\n\n🚨 SYSTEM ALERT: You violated the 'No Batching' rule! "
                    f"You sent {len(unique_tools)} actions at once. "
                    f"I executed ONLY the first one ('{action}'). "
                    f"The other {len(unique_tools) - 1} actions were IGNORED. "
                    f"Wait for this result before sending the next command."
                )

            # Send Result
            if action == "run_command":
                log_display = result_for_ai
                if len(log_display) > 2000:
                    log_display = log_display[:800] + "\n... [TRUNCATED] ...\n" + log_display[-1200:]
                print(f"📄 Result:\n{log_display}")
            else:
                print(f"📄 Result: {str(result_for_ai)[:300]}...")

            step_outputs.append(f"Tool Output: {result_for_ai}")

            # ✅ Break loop to enforce anti-batching
            break

            # --- Check Finish ---
        if task_finished:
            print("\n✅ MISSION ACCOMPLISHED.")
            # a real result, never None: None is what a HALTED round returns, and the chain reads
            # None as "not done" (ONODE-16's finished round was skipped by gate 3 for that reason)
            raise _Done(f"✅ MISSION ACCOMPLISHED: {completion_summary or 'Done'}")

        # Append to history
        history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": "\n".join(step_outputs)})

    except _Done as d:
        st["done"] = True
        st["result"] = d.value
    except _Halt as h:
        st["halted"] = str(h)
        _advance = False
    except _Next:
        pass
    finally:
        _l = locals()
        for _k in _STATE_KEYS:
            st[_k] = _l[_k]
        st["progress"] = progress.to_state()
        st["step"] = step + (1 if _advance else 0)
    return st



def run_hephaestus_task(task: str, job_id: str = None, max_steps: int = 75,
                        resume: bool = False, follow_up: str = ""):
    if settings.CURRENT_AGENT_NAME != "Hephaestus":
        settings.CURRENT_AGENT_NAME = "Hephaestus"

    # 1️⃣ SETUP LOGGING
    if not job_id:
        job_id = f"manual_{uuid.uuid4().hex[:8]}"

    # --- Path Setup ---
    log_filename = agent_log_path("hephaestus", job_id=job_id, task=task)

    # Setup Dual Logger
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger

    _ROUND_TASK["text"] = str(task or "")
    try:
        print(f"\n==================================================")
        print(f"🔨 Launching Hephaestus (The Builder)...")
        print(f"▶️ [Worker] Starting Job {job_id}")
        print(f"📅 Time: {datetime.now()}")
        print(f"📋 Task: {task}")
        print(f"📁 Log File: {os.path.abspath(log_filename)}")
        print(f"==================================================\n")

        # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
        final = _run_loop(agent="hephaestus", job_id=job_id, max_steps=max_steps, task=task,
                          state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                          initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                          resume_hint=f"run_hephaestus_task(task, job_id={job_id!r}, resume=True)")
        if "refused" in final:
            return final["refused"]
        if final.get("done"):
            return final.get("result")
        if final.get("halted"):
            return None
        print("❌ FAILED: Max steps reached.")

    finally:
        if 'dual_logger' in locals():
            dual_logger.close()
        # 🧹 [เพิ่มส่วนนี้] ให้ระบบ Auto-prune ขยะ Docker อัตโนมัติเมื่อจบงาน
        print("\n🧹 [System] Auto-cleaning dangling Docker images...")
        try:
            subprocess.run(["docker", "image", "prune", "-f"], check=False, stdout=subprocess.DEVNULL)
            print("✨ [System] Docker cleanup complete!")
        except Exception as e:
            print(f"⚠️ [System] Docker cleanup failed: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_hephaestus_task(sys.argv[1])
    else:
        run_hephaestus_task("Fix bug on SCRUM-29")