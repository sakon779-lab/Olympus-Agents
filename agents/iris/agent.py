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
from core import design_system as ds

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


def get_design_system(issue_key: str) -> str:
    """The project's design system — `.olympus/design/tokens.css` + `design.md` on the card's
    branch, else main. When it exists the mockup EMBEDS the tokens verbatim and follows the guide;
    when it does not, this card creates it (tokens_css + design_md in the same save)."""
    key = (issue_key or "").strip().upper()
    try:
        found = ds.design_system_from_git(key)
    except Exception as e:  # noqa: BLE001
        return f"[ERROR] could not read the project's design system: {e}"
    brand = (found or {}).get("brand")
    brand_note = (f"\n\n### {ds.BRAND_REL} — the TEAM's brand (it wins over your taste)\n{brand.strip()}\n"
                  + (f"→ derive the palette from its primary colour: derive_palette(\"{ds.brand_primary(brand)}\")"
                     if ds.brand_primary(brand) else "") if brand else
                  f"\n\nNo {ds.BRAND_REL}: the team has not given a brand. Propose one in design.md's Brand "
                  f"section (who uses it, three personality words, the seed colour from the subject's world and why).")
    if not found or not found.get("tokens_css"):
        floor = "\n".join(f"  {n}: {what}" for n, what in ds.REQUIRED_TOKENS.items())
        return ("[SUCCESS] no design system in this project yet — THIS CARD CREATES IT. In the same "
                "save_ui_contract call pass `tokens_css` (a ```css block → \"tokens_css\": \"LAST_CSS_BLOCK\") "
                "and `design_md` (a ```markdown block → \"design_md\": \"LAST_MD_BLOCK\"); the mockup's :root "
                "carries the same tokens. Required token roles:\n" + floor
                + "\nContrast checked at save: ink / muted / danger on bg and surface, on-accent on accent — ≥ 4.5:1."
                + "\nBuild the colours as a SYSTEM: derive_palette(seed) — never hexes picked one by one."
                + brand_note)
    guide = found.get("guide") or "(no design.md — follow the tokens)"
    return (f"[SUCCESS] the project HAS a design system ({found['ref']}). Embed these tokens VERBATIM in the "
            f"mockup's :root (you may add tokens, never change one — a change is a person's PR), follow the "
            f"guide, and make this screen look like a page of the same app. Save WITHOUT tokens_css.\n\n"
            f"### {ds.TOKENS_REL}\n```css\n{found['tokens_css'].strip()}\n```\n\n### {ds.GUIDE_REL}\n{guide.strip()}")


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _keeps_page_gaps(key: str, contract: dict, ui: dict, mockup_html: str) -> list:
    """artifact.ui_keeps_page: a page that already runs on QA is drawn from what it shows (core/live_page)."""
    from core import live_page, policy
    from core import guard_fires as _gf
    gid = "artifact.ui_keeps_page"
    mode = policy.mode_for(gid, key)
    if mode == "off":
        return []
    try:
        snaps = live_page.page_snapshots(key, contract)
        found = live_page.mockup_gaps(mockup_html, ui, snaps, contract)
    except Exception as e:  # noqa: BLE001 — cannot render the page = no verdict about the drawing
        print(f"⚠️ {gid}: could not compare with the running page: {e}")
        return []
    if not found:
        return []
    _gf.fired(gid, "block" if mode == "enforce" else "advisory", agent="Iris", key=key)
    if mode == "advisory":
        print(f"⚠️ {gid} (advisory): " + " | ".join(found))
        return []
    return [f"{gid}: {g}" for g in found]


def _page_brief(task: str) -> str:
    """The page as it runs on QA, for a card that works on a page that already ships (core/live_page)."""
    m = re.search(r"\b[A-Z][A-Z0-9]+-\d+\b", task or "")
    if not m:
        return ""
    try:
        from core import live_page
        contract = _get_contract(m.group(0)) or {}
        snaps = live_page.page_snapshots(m.group(0), contract)
        return live_page.brief(snaps, contract.get("ui"))
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ the running page could not be read for the brief: {e}")
        return ""


def save_ui_contract(issue_key: str, ui, mockup_html: str, tokens_css: str = "", design_md: str = "") -> str:
    """Validate ui + mockup (+ the design floor and the project's design system) against the
    contract, write them on the card's branch (the `ui` section of <KEY>.json + <KEY>.ui.html,
    and — the first UI card only — .olympus/design/tokens.css + design.md), commit, push, publish."""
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
    # the project's design system: embedded verbatim when it exists, created by this card when not
    gaps, project_css, creating = [], None, False
    try:
        existing = ds.design_system_from_git(key)
    except Exception:  # noqa: BLE001 — a read that cannot run is "none known"
        existing = None
    if existing and not existing.get("tokens_css"):
        existing = {"brand": existing.get("brand")} if existing.get("brand") else None
        brand_only = True
    else:
        brand_only = False
    if existing and existing.get("tokens_css"):
        project_css = existing["tokens_css"]
        if _norm(tokens_css) and _norm(tokens_css) != _norm(project_css):
            gaps.append(f"the project already has {ds.TOKENS_REL} ({existing['ref']}); a change to the design "
                        f"system is a person's PR, not this card's — save WITHOUT tokens_css and embed the "
                        f"project's tokens verbatim (you may add tokens inside the mockup's :root)")
    else:
        creating = True
        existing = existing if brand_only else None
        if not _norm(tokens_css):
            gaps.append(f"this project has no design system yet — this card creates it: pass tokens_css "
                        f"(```css block → \"tokens_css\": \"LAST_CSS_BLOCK\") and design_md "
                        f"(```markdown block → \"design_md\": \"LAST_MD_BLOCK\") in this same save")
        else:
            gaps += [f"tokens.css: {g}" for g in ds.validate_tokens_css(tokens_css)]
            project_css = tokens_css
        if _norm(tokens_css) and not _norm(design_md):
            gaps.append("design_md is empty — the design plan (palette with what each colour is for, the two "
                        "faces and their roles, type scale, spacing, layout concept, three principles) is "
                        "what the next card's designer reads")
        elif _norm(tokens_css):
            gaps += [f"design.md: {g}" for g in ds.design_rationale_gaps(design_md, tokens_css,
                                                                         (existing or {}).get("brand"))]
    ui["design"] = {"tokens": ds.TOKENS_REL, "guide": ds.GUIDE_REL, "created_by": key if creating else "project"}
    merged = dict(contract, ui=ui)
    gaps += uc.validate_ui(merged) + uc.validate_mockup(mockup_html, ui)
    gaps += uc.missing_via(ui)
    gaps += [f"design: {g}" for g in ds.validate_design(mockup_html, project_css)]
    gaps += _keeps_page_gaps(key, contract, ui, mockup_html)
    # a page that already ships: the review after the deploy compares ARRANGEMENT, the look stays (DECO-86 r13)
    try:
        from core import live_page as _lp
        if _lp.applies(key, contract) and _lp.page_snapshots(key, contract):
            ui["existing_page"] = True
    except Exception:  # noqa: BLE001 — no renderer / no QA: the full design review stays
        pass
    if gaps:
        return ("[ERROR] ❌ UI contract not saved (" + str(len(gaps)) + " gap(s)). Fix ALL and save again:\n"
                + "\n".join(f"  - {g}" for g in gaps))
    look = ""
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
            rels = [os.path.relpath(html_path, ws).replace("\\", "/")]
            if creating:
                for rel, text in ((ds.TOKENS_REL, tokens_css), (ds.GUIDE_REL, design_md)):
                    p = os.path.join(ws, rel.replace("/", os.sep))
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(str(text).rstrip() + "\n")
                    rels.append(rel)
            note = str(commit_and_push_paths(ws, rels, f"Design({key}): UI mockup"
                                             + (" + the project's design system" if creating else "")))
            ds.forget(key)
            look = ds.impression(html_path)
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
            f"{len(uc.testids(ui))} testIDs, mockup {uc.mockup_rel(key)} on the card's branch"
            + (f" — and the project's design system {ds.TOKENS_REL} + {ds.GUIDE_REL} (created by this card)"
               if creating else "")
            + f".\n{pub[:300]}\n"
            + (f"🖼️ Impression (VLM, advisory): {look}\n" if look else "")
            + "Next: task_complete — unless the impression scores 2/5 or less: then redraw and save again first. "
              "A redraw improves how the content is laid out; it never invents content the page and the card do "
              "not have (DECO-86: made-up steps and a new hero title reached the live site).")


from agents.aegis.agent import read_source  # noqa: E402 — the project's main through Apollo's clone

def derive_palette(seed: str, neutral: str = "tinted") -> str:
    """The project's colour SYSTEM from one seed colour (core/palette.py): every role, contrast
    guaranteed, semantic colours separate from the accent. The seed is the team's brand primary
    (brand.md) or the colour you chose from the subject's world — say why in design.md."""
    from core.palette import derive_palette as _derive, tokens_css as _css
    try:
        tokens, report = _derive(str(seed or "").strip(), str(neutral or "tinted").strip())
    except ValueError as e:
        return f"[ERROR] {e} — seed is a #rrggbb colour; neutral is tinted | warm | cool | pure"
    return ("[SUCCESS] colour tokens for your tokens.css :root (add the fonts, sizes, spacing, radius):\n"
            "```css\n" + _css(tokens) + "```\n" + "\n".join(report)
            + "\nUse: bg ≈ 60% of the screen, surface/line ≈ 30%, the accent ≈ 10% — the primary action "
              "and the selected option only. Errors use --color-danger (+ -soft background + an icon), never "
              "the accent.")


TOOLS = {
    "derive_palette": derive_palette,
    "get_jira_issue": get_jira_issue,
    "get_design_contract": get_design_contract,
    "read_card_mockups": read_card_mockups,
    "get_design_system": get_design_system,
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
4. `get_design_system(issue_key)` — the project's design system (`.olympus/design/tokens.css` +
   `design.md`). Call it FIRST: when it exists, embed the tokens verbatim and follow the guide; when
   the project has none, this card creates it (tokens_css + design_md in the same save).
5. `derive_palette(seed, neutral="tinted")` — the colour SYSTEM from one seed colour (#rrggbb): every
   role with contrast guaranteed. The seed is brand.md's primary colour, or the one you chose from the
   subject's world — say why in design.md. neutral: tinted | warm | cool | pure.
6. `read_source(issue_key, path="")` — a file of the project's main (no path = the file list). For a
   card that changes a screen the app ALREADY has, read that screen first and keep its existing
   `testID`s — renaming an id breaks every QA flow that drives it.
7. `save_ui_contract(issue_key, ui, mockup_html, tokens_css="", design_md="")` — validates (ui,
   mockup, the design floor and contrast, the project's tokens unchanged), writes, commits, publishes.
   `tokens_css` + `design_md` only when the project has no design system yet (design.md then needs
   its Brand and Palette sections — the save checks them).
8. `task_complete(summary)` — after a ✅ save only.

*** ⚠️ PROTOCOL (content detachment) ***
No HTML, CSS or Markdown goes inside the JSON. Write each in its own fenced block FIRST, then the action
with the placeholder — the loop substitutes the LAST block of each kind:
  ```html → "mockup_html": "LAST_CODE_BLOCK" · ```css → "tokens_css": "LAST_CSS_BLOCK" ·
  ```markdown → "design_md": "LAST_MD_BLOCK". The `ui` object goes inline in args.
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
            + "\n\n" + skills["15-ux-process.md"]
            + "\n\n" + skills["20-design-principles.md"]
            + "\n\n" + skills["25-color-and-theme.md"]
            + ("\n\n" + skills["mockup-rules.md"] if skills["mockup-rules.md"] else "")
            + _TOOLS_TEXT)


SYSTEM_PROMPT = build_system_prompt()

_HTML_BLOCK_RE = re.compile(r"```html\s*\n(.*?)```", re.DOTALL)
# one placeholder per kind of block: the mockup, the project's tokens, its design guide
_BLOCK_RES = {
    "LAST_CODE_BLOCK": _HTML_BLOCK_RE,
    "LAST_CSS_BLOCK": re.compile(r"```css\s*\n(.*?)```", re.DOTALL),
    "LAST_MD_BLOCK": re.compile(r"```(?:markdown|md)\s*\n(.*?)```", re.DOTALL),
}
_FENCES_RE = re.compile(r"```(?:html|css|markdown|md)\s*\n.*?```", re.DOTALL)


def _blocks_in(content: str) -> dict:
    """{placeholder: last block of that kind} for every kind the reply carries."""
    out = {}
    for ph, rx in _BLOCK_RES.items():
        blocks = rx.findall(content or "")
        if blocks:
            out[ph] = blocks[-1]
    return out


def _substitute_blocks(content: str, args: dict, remembered: dict = None) -> dict:
    """Each placeholder value in args becomes the LAST fenced block of its kind in the reply —
    or, when this reply has none of that kind, the block the PREVIOUS replies carried. ONODE-24's
    dry run (7 Nov 2026): the model wrote the three blocks in one reply whose action JSON did not
    parse, then re-sent the action alone; the placeholders went to the tool as literal text and it
    answered "89 gaps". A block already written is not asked for twice."""
    out = dict(args or {})
    here = _blocks_in(content)
    for k, v in list(out.items()):
        if isinstance(v, str) and v in _BLOCK_RES:
            if v in here:
                out[k] = here[v]
            elif remembered and remembered.get(v):
                out[k] = remembered[v]
    return out


def _unsubstituted(args: dict) -> list:
    return [k for k, v in (args or {}).items() if isinstance(v, str) and v in _BLOCK_RES]


_substitute_html = _substitute_blocks


# ==============================================================================
# 🧭 THE LOOP (core/loop_graph.py)
# ==============================================================================
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ("history", "no_action_turns", "max_no_action", "saved", "last_blocks")
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    return _checkpoint_state("iris", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    saved = False
    last_blocks = {}        # the newest ```html / ```css / ```markdown block seen, per kind
    # the card's app stack picks the mockup rules (phone screen vs web page)
    history = [{"role": "system", "content": build_system_prompt(_stack_for_task("Iris", task))},
               {"role": "user", "content": task}]
    page = _page_brief(task)
    if page:
        history[-1]["content"] = f"{task}\n\n{page}"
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
    last_blocks = dict(st.get("last_blocks") or {})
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
        last_blocks.update(_blocks_in(content))
        # the HTML block is not JSON: strip it before the parser looks for the action
        tool_calls = _extract_all_jsons(sanitize_json_input(_FENCES_RE.sub("", content)))
        if not tool_calls:
            history.append({"role": "assistant", "content": content})
            no_action_turns += 1
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the round")
                raise Done(f"❌ Stalled: {no_action_turns} turns with no action JSON. Last reply:\n{content[:1500]}")
            # WHAT was unreadable, not "no action found" — the same reply came back otherwise
            from core.parser import why_no_action
            history.append({"role": "user", "content": why_no_action(content)})
            raise Next()
        no_action_turns = 0
        call = tool_calls[0]
        action, args = call.get("action"), _substitute_blocks(content, call.get("args", {}) or {}, last_blocks)
        missing_blocks = _unsubstituted(args)
        if missing_blocks:
            kinds = {"LAST_CODE_BLOCK": "```html", "LAST_CSS_BLOCK": "```css", "LAST_MD_BLOCK": "```markdown"}
            want = ", ".join(f"{k} ← {kinds[args[k]]}" for k in missing_blocks)
            history.append({"role": "assistant", "content": content})
            history.append({"role": "user", "content": (
                f"Tool Output ({action}): ❌ NOT RUN — {want}: no such fenced block in this reply or any "
                f"earlier one, so the placeholder would have gone to the tool as literal text. Write the "
                f"block(s) in this reply, directly above the action JSON, and send the action again.")})
            print(f"🚫 {action}: placeholder(s) without a block — {want}")
            raise Next()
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
    if final.get("saved"):
        # DECO-86 r12: the save that passed was the last step's; "ran out of steps" paused a delivered ui
        return "✅ UI contract saved and published (the round reached its step limit before task_complete)." + tail
    return "❌ Iris ran out of steps without a published UI contract." + tail
