# -*- coding: utf-8 -*-
"""Iris — the UX/UI designer. Writes the `ui` section of a card's Design Contract and renders it
as a static HTML mockup, on the card's branch next to Prometheus's contract (5 Nov 2026).

She draws the mockup herself; when a person attached one, she follows it (read through the VLM)
and theirs wins on conflict. She writes no app code and no tests: the coder gives every element
the testID she declared, the test designer drives those ids and asserts her `shows`, and Themis
checks all three against her (core/ui_contract.py holds every check).
"""
import json
import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Dict

import core.network_fix  # noqa: F401
from core.config import settings
from core.llm_client import LLMQueryError, query_qwen_with_retry
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input
from core.ticket_key import TICKET_KEY
from core.tool_result import is_success_output
from core import ui_contract as uc

# the first agent module imported in a process sets the root log format; without this line the
# save tool's lazy import of agents.prometheus.agent did, and every later line of an Iris or
# Themis run read "[Prometheus]" (cosmetic — the usage rows carried the right agent)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Iris] %(message)s')
logger = logging.getLogger("Iris")
_ACTIONS: list = []


@contextmanager
def _as(agent: str):
    """The contract lives in the writer's (Prometheus's) clone and is placed by his functions,
    which read the identity for the workspace path. Iris's own LLM calls stay tagged Iris —
    only the file placement borrows the name."""
    prev = settings.CURRENT_AGENT_NAME
    settings.CURRENT_AGENT_NAME = agent
    try:
        yield
    finally:
        settings.CURRENT_AGENT_NAME = prev


# ==============================================================================
# 🛠️ TOOLS
# ==============================================================================
from core.tools.jira_ops import get_jira_issue  # noqa: E402
from core.tools.apollo_client import get_design_contract as _get_contract  # noqa: E402


def get_design_contract(issue_key: str) -> str:
    c = _get_contract(issue_key)
    if not c:
        return f"[ERROR] no Design Contract for {issue_key} yet — Prometheus publishes first"
    return "[SUCCESS] " + json.dumps(c, ensure_ascii=False, indent=1)


def read_card_mockups(issue_key: str) -> str:
    """What a person attached: every image on the card, read by the VLM into texts / controls /
    layout, with its url (goes into ui.reference_images). None = Iris draws from scratch."""
    from core.tools.jira_ops import get_issue_image_attachments
    from core.vlm_client import describe_image
    images, warnings = get_issue_image_attachments(issue_key)
    if not images:
        return "[SUCCESS] no mockup attached — draw it yourself (ui.source = 'iris')" + "".join(f"\n⚠️ {w}" for w in warnings)
    out = []
    for att in images:
        seen = describe_image(att["content"])
        out.append(f"### {att['filename']} — {att['attachment_url']}\n{seen or '(the VLM could not read this image)'}")
    return ("[SUCCESS] a person attached a mockup — follow it (ui.source = 'human', reference_images = the urls "
            "below; theirs wins on conflict; add what it leaves unshown and note it in ui.notes)\n\n"
            + "\n\n".join(out) + "".join(f"\n⚠️ {w}" for w in warnings))


def save_ui_contract(issue_key: str, ui, mockup_html: str) -> str:
    """Validate ui + mockup against the contract, write both into the contract on the card's
    branch (the `ui` section of <KEY>.json + <KEY>.ui.html), commit, push, publish to the KB."""
    key = (issue_key or "").strip().upper()
    if isinstance(ui, str):
        try:
            ui = json.loads(ui)
        except ValueError as e:
            return f"[ERROR] ❌ ui is not valid JSON: {e}"
    if not isinstance(ui, dict):
        return "[ERROR] ❌ ui must be an object (see the skill for its shape)"
    contract = _get_contract(key)
    if not contract:
        return f"[ERROR] ❌ no Design Contract for {key} — nothing to attach a ui to"
    ui = dict(ui, mockup=uc.mockup_rel(key))
    merged = dict(contract, ui=ui)
    gaps = uc.validate_ui(merged) + uc.validate_mockup(mockup_html, ui)
    if gaps:
        return ("[ERROR] ❌ UI contract not saved (" + str(len(gaps)) + " gap(s)). Fix ALL and save again:\n"
                + "\n".join(f"  - {g}" for g in gaps))
    try:
        with _as("Prometheus"):
            from agents.prometheus.agent import _ensure_design_workspace, _persist_contract
            from core.tools.apollo_client import publish_design_contract
            from core.tools.git_ops import commit_and_push_paths
            ws = _ensure_design_workspace(key)
            json_path, _md = _persist_contract(merged, f"{key}.json")
            html_path = os.path.join(ws, uc.mockup_rel(key).replace("/", os.sep))
            os.makedirs(os.path.dirname(html_path), exist_ok=True)
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(mockup_html)
            rel = os.path.relpath(html_path, ws).replace("\\", "/")
            note = str(commit_and_push_paths(ws, [rel], f"Design({key}): UI mockup"))
            if note.startswith("❌"):
                return f"[ERROR] {note}"
            pub = str(publish_design_contract(key))
            if pub.startswith("❌"):
                return f"[ERROR] {pub}"
    except Exception as e:  # noqa: BLE001
        return f"[ERROR] ❌ could not place the UI contract on the card's branch: {e}"
    n_screens = len(ui.get("screens") or [])
    _ACTIONS.append(f"🎨 {key}: ui ({n_screens} screen(s), {len(uc.testids(ui))} testIDs) + mockup published")
    return (f"[SUCCESS] ✅ UI contract saved and published for {key}: {n_screens} screen(s), "
            f"{len(uc.testids(ui))} testIDs, mockup {uc.mockup_rel(key)} on the card's branch.\n{pub[:300]}\n"
            f"Next: task_complete.")


from agents.aegis.agent import read_source  # noqa: E402 — the project's main through Apollo's clone

TOOLS = {
    "get_jira_issue": get_jira_issue,
    "get_design_contract": get_design_contract,
    "read_card_mockups": read_card_mockups,
    "read_source": read_source,
    "save_ui_contract": save_ui_contract,
}

from core.guard_runtime import run_tool  # noqa: E402


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    try:
        raw = TOOLS[tool_name](**(args or {}))
        raw = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        return {"success": is_success_output(raw), "output": raw}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT
# ==============================================================================
# skills = the neutral UI-contract rules + the active stack's slot (agents/iris/skills/stacks/
# <stack>/mockup-rules.md: a phone screen vs a web page) — see core/roles.py. The stack is the
# card's APP stack (react-native → phone; python-fastapi / node-ts → web page).
from core.roles import (load_role as _load_role, prompt_head as _prompt_head,  # noqa: E402
                        skill_texts as _skill_texts, stack_for_task as _stack_for_task)
_SKILLS = _skill_texts("Iris", _load_role("Iris").stack.get("default"))

_TOOLS_TEXT = """

*** 🛠️ TOOLS ***
1. `get_jira_issue(issue_key)` — the card.
2. `get_design_contract(issue_key)` — Prometheus's contract: endpoints, error_contract (the details
   your states must show verbatim), worked_examples (the results your states show), obligation ids.
3. `read_card_mockups(issue_key)` — what a person attached, read by the VLM.
4. `read_source(issue_key, path="")` — a file of the project's main (no path = the file list). For a
   card that changes a screen the app ALREADY has, read that screen first and keep its existing
   `testID`s — renaming an id breaks every QA flow that drives it.
5. `save_ui_contract(issue_key, ui, mockup_html)` — validates, writes, commits, publishes.
6. `task_complete(summary)` — after a ✅ save only.

*** ⚠️ PROTOCOL (content detachment) ***
The mockup HTML never goes inside the JSON. Write it in a ```html block FIRST, then the action with
"mockup_html": "LAST_CODE_BLOCK" — the loop substitutes the block. The `ui` object goes inline in args.
One action per turn, strict JSON, wait for the result:

```html
<!doctype html> ... one <article data-screen="quote"> with one <section data-state="..."> per state ...
```
{ "action": "save_ui_contract", "args": { "issue_key": "ONODE-14", "ui": { ... }, "mockup_html": "LAST_CODE_BLOCK" } }
"""


def build_system_prompt(stack: str = None) -> str:
    """Role head → the UI-contract rules → the stack's mockup rules → tools + protocol."""
    if stack is None:
        stack = _load_role("Iris").stack.get("default")
    skills = _skill_texts("Iris", stack)
    head = _prompt_head("Iris", stack)
    return (head + "\n\n" + skills["10-ui-contract.md"]
            + ("\n\n" + skills["mockup-rules.md"] if skills["mockup-rules.md"] else "")
            + _TOOLS_TEXT)


SYSTEM_PROMPT = build_system_prompt()

_HTML_BLOCK_RE = re.compile(r"```html\s*\n(.*?)```", re.DOTALL)


def _substitute_html(content: str, args: dict) -> dict:
    if any(v == "LAST_CODE_BLOCK" for v in (args or {}).values()):
        blocks = _HTML_BLOCK_RE.findall(content)
        if blocks:
            args = {k: (blocks[-1] if v == "LAST_CODE_BLOCK" else v) for k, v in args.items()}
    return args


# ==============================================================================
# 🧭 THE LOOP (core/loop_graph.py)
# ==============================================================================
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ("history", "no_action_turns", "max_no_action", "saved")
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    return _checkpoint_state("iris", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    saved = False
    # the card's app stack picks the mockup rules (phone screen vs web page)
    history = [{"role": "system", "content": build_system_prompt(_stack_for_task("Iris", task))},
               {"role": "user", "content": task}]
    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    saved = st["saved"]
    step = st["step"]
    max_steps = st["max_steps"]
    _advance = True
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        from core.history_trim import compact_history
        history = compact_history(history, agent="Iris")
        try:
            content = query_qwen_with_retry(history, agent="Iris", think=False)
        except LLMQueryError as e:
            raise Halt(f"LLM query failed after retries: {e}")
        print(f"🤖 Iris: {content[:120]}...")
        # the HTML block is not JSON: strip it before the parser looks for the action
        tool_calls = _extract_all_jsons(sanitize_json_input(_HTML_BLOCK_RE.sub("", content)))
        if not tool_calls:
            history.append({"role": "assistant", "content": content})
            no_action_turns += 1
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the round")
                raise Done(f"❌ Stalled: {no_action_turns} turns with no action JSON. Last reply:\n{content[:1500]}")
            history.append({"role": "user", "content": (
                "No action JSON found. Call exactly one tool, or finish with "
                '{"action": "task_complete", "args": {"summary": "..."}}.')})
            raise Next()
        no_action_turns = 0
        call = tool_calls[0]
        action, args = call.get("action"), _substitute_html(content, call.get("args", {}) or {})
        if action == "task_complete":
            if not saved:
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user", "content": "Tool Output (task_complete): ❌ REJECTED — no UI contract "
                                                           "has been saved and published yet (save_ui_contract must "
                                                           "return ✅ first)."})
                raise Next()
            raise Done("✅ " + str(args.get("summary", "Done")) + "\n" + "\n".join(_ACTIONS))
        if action not in TOOLS:
            out = f"❌ Error: Tool '{action}' not found."
        else:
            print(f"🔧 Executing: {action}")
            out = run_tool("Iris", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)["output"]
            if action == "save_ui_contract" and out.startswith("[SUCCESS]"):
                saved = True
        print(f"📄 Result: {out[:240]}")
        history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": f"Tool Output ({action}): {out}"})
    except Done as d:
        st["done"] = True
        st["result"] = d.value
    except Halt as h:
        st["halted"] = str(h)
        _advance = False
    except Next:
        pass
    finally:
        pack_locals(st, locals(), _STATE_KEYS, step, _advance)
    return st


def run_iris_task(task: str, max_steps: int = 20, job_id: str = None, resume: bool = False, follow_up: str = ""):
    settings.CURRENT_AGENT_NAME = "Iris"
    from core.agent_context import tag_run_from_task
    tag_run_from_task(task)
    _ACTIONS.clear()
    m = re.search(TICKET_KEY, (task or "").upper())
    key = m.group(0) if m else ""
    import uuid
    job_id = job_id or f"iris_{uuid.uuid4().hex[:8]}"
    final = _run_loop(agent="iris", job_id=job_id, max_steps=max_steps, task=task,
                      resume=resume, follow_up=follow_up, initial_state=_initial_state, turn=_turn,
                      state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                      resume_hint=f"run_iris_task(task, job_id={job_id!r}, resume=True)")
    tail = "\n\nThis round:\n" + ("\n".join(f"  {a}" for a in _ACTIONS) or "  (nothing published)")
    if "refused" in final:
        return final["refused"]
    if final.get("done"):
        return str(final.get("result")) + tail
    if final.get("halted"):
        return None
    return "❌ Iris ran out of steps without a published UI contract." + tail
