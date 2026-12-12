"""Aegis — the blue team. Triages Ares's findings, designs layered defenses as fix cards, and
closes a finding only when its replay says CLOSED.

It writes no code: the fix goes through the team's normal chain (Prometheus → contract →
Hephaestus → Hermes), and the proof is the red team's own replay (core/security_probe.replay).
"""
import json
import logging
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime
from typing import Any, Dict

import core.network_fix  # noqa: F401
from core.config import settings
from core.llm_client import LLMQueryError, query_qwen_with_retry
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input
from core.ticket_key import TICKET_KEY
from core.tool_result import is_success_output
from core import security_probe as sp
from core import finding_record as fr

logger = logging.getLogger("Aegis")
_ACTIONS: list = []        # what this round did (cards opened, findings closed) — for the summary


def _finding(fid: str) -> Dict:
    for f in sp.load_findings():
        if f.get("id") == str(fid).strip().upper():
            return f
    raise KeyError(f"no finding {fid} — list_findings shows what exists")


# ==============================================================================
# 🛠️ TOOLS
# ==============================================================================
def list_findings(issue_key: str = None, status: str = None) -> str:
    rows = [f for f in sp.load_findings()
            if (not issue_key or f.get("issue_key") == issue_key.strip().upper())
            and (not status or f.get("status") == status)]
    if not rows:
        return "[SUCCESS] no findings match"
    return "[SUCCESS] " + "\n".join(
        f"{f['id']} [{f['severity']}] {f['status']}{' · card ' + f['fix_card'] if f.get('fix_card') else ''}"
        f" · {f['endpoint']} · {f['title']}\n   impact: {str(f.get('impact'))[:200]}" for f in rows)


def replay_finding(finding_id: str) -> str:
    f = _finding(finding_id)
    verdict, transcript = sp.replay(f["steps"], sp.Session(f["issue_key"]))
    return f"[SUCCESS] {f['id']} replay: {verdict.upper()}\n{transcript}"


def _dismissable(f: Dict) -> bool:
    """Would dismiss_finding accept this finding today (a dependency it needs, designed behaviour, or
    evidence HTTP erases)? Otherwise a refuted verdict waits for a person."""
    if f.get("precondition") != sp.ATTACKER or sp.protocol_normalised(f.get("steps") or []):
        return True
    evidence = [s for s in sp.normalize_steps(f.get("steps") or []) if isinstance(s, dict)
                and not s.get("setup") and s.get("expect")]
    only_requests = bool(evidence) and all(isinstance(s.get("request"), dict) for s in evidence)
    if f.get("documented_by") or not (sp.claims_undocumented(f.get("title"), f.get("impact")) or only_requests):
        return False
    return bool(sp.documented_behaviour(f.get("steps") or [], f.get("issue_key"), values=True))


def triage_finding(finding_id: str, verdict: str, severity: str, input_controller: str, before: str,
                   gain: str, blast_radius: str, preconditions: str, reason: str, evidence: str,
                   would_need: str = None, would_give: str = None) -> str:
    """The second check (12 Dec 2026, after cloudflare/security-audit-skill): five facts, written
    BEFORE the verdict, and a verdict that must follow from them. The red team found the hole; this
    asks whether it is one — who controls the input, what they could already do, what the finding
    adds (`gain`), whose data or money it reaches, and what must be true first."""
    f = _finding(finding_id)
    problems, t = fr.triage_problems(f, verdict, severity, input_controller, before, gain, blast_radius,
                                     preconditions, reason, evidence, would_need, would_give)
    if problems:
        return "[ERROR] ❌ NOT TRIAGED — the verdict must follow from the facts:\n- " + "\n- ".join(problems)
    v = t["verdict"]
    status = f.get("status")
    if v in ("refuted", "not-security") and status in ("open", "triaged"):
        status = "refuted"
    elif status in ("open", "refuted"):
        status = "triaged"
    note = f"triage {datetime.now():%Y-%m-%d}: {v}, {f['severity']} → {t['severity']} — {t['reason']}"
    sp.update_finding(f["id"], severity=t["severity"], note=note, status=status, triage=t)
    _ACTIONS.append(f"⚖️ {f['id']} triaged {v} ({t['severity']})")
    head = f"[SUCCESS] {f['id']} triaged {v} ({t['severity']})"
    if v == "confirmed":
        return head + " — design the defense and open_fix_card."
    if v in ("refuted", "not-security"):
        if _dismissable(f):
            return head + " — dismiss_finding it with this reason."
        return (head + f" — HELD FOR A PERSON: the attacker's own steps reproduce it, so only a person "
                f"dismisses it (`python -m tools.finding_decide {f['id']} --dismiss \"<reason>\"`) or upholds it "
                f"(`--uphold`). Open no card.")
    return head + (f" — a person decides whether it is worth a card (`python -m tools.finding_decide {f['id']} "
                   f"--uphold \"<reason>\"` makes it confirmed). Open no card.")


def _card_key(key: str) -> str:
    """The card a key names — a finding id (SEC-ONODE-42-1) or its prefix (SEC-ONODE-42) means
    the attacked card. Aegis passed both on SEC-ONODE-16-2 and SEC-ONODE-42-1 and got "no contract"
    / "registers no repo" until it guessed the card."""
    k = str(key or "").strip().upper()
    if k.startswith("SEC-"):
        f = next((x for x in sp.load_findings() if str(x.get("id", "")).upper() == k), None)
        if f and f.get("issue_key"):
            return str(f["issue_key"]).upper()
        m = re.match(r"SEC-([A-Z][A-Z0-9]*-\d+)", k)
        if m:
            return m.group(1)
    return k


def get_contract(issue_key: str) -> str:
    from core.contract_store import contract_from_git
    issue_key = _card_key(issue_key)
    c = contract_from_git(issue_key)
    return "[SUCCESS] " + json.dumps(c, ensure_ascii=False)[:9000] if c else f"[ERROR] no contract for {issue_key}"


def read_source(issue_key: str, path: str = "") -> str:
    """A file of the project's main with line numbers (or, with no path, the list of its files) —
    read through Apollo's own clone, never an agent's workspace."""
    return fr.read_project_source(_card_key(issue_key), path)


def open_fix_card(finding_id: str, summary: str, description: str) -> str:
    """ONE card per finding, in its project, of the attacked card's type, linked to it."""
    f = _finding(finding_id)
    if f.get("fix_card"):
        return f"[SUCCESS] {f['id']} already has fix card {f['fix_card']} — not opened twice"
    # a finding recorded before Ares checked reachability is checked here: it needs a stubbed
    # dependency failure and shows the service refusing work → resilience, not a hole to fix
    if any(isinstance(st, dict) and "arm" in st for st in f.get("steps") or []) \
            and sp.proves_unavailability(f.get("steps")) \
            and f.get("precondition") != sp.ATTACKER:
        return (f"[ERROR] ❌ NO CARD — {f['id']} shows the service refusing work (5xx/429) after a "
                f"stubbed dependency answered badly. No outside attacker controls that dependency, "
                f"and failing closed when it fails is resilience. Triage it `info` with that reason "
                f"(SEC-ONODE-15-1 / ONODE-20).")
    # The card follows the second check: only a confirmed triage gets one (security.triage_facts).
    # A finding from before the structured record (no fingerprint) is triaged the same way first.
    verdict = fr.triage_verdict(f)
    if verdict != "confirmed":
        return (f"[ERROR] ❌ NO CARD — {f['id']} " + (f"was triaged {verdict}: a person decides whether it is worth a card "
                f"(`python -m tools.finding_decide {f['id']} --uphold \"<reason>\"`)." if verdict else
                "has not been triaged. triage_finding first: the five facts, then the verdict; a card opens "
                "only on `confirmed`."))
    t = f["triage"]
    facts = (f"ผลตรวจรอบสอง / Second check (Aegis): {t['verdict']}, {t['severity']}\n"
             f"  who controls the input: {t['input_controller']}\n  what they could already do: {t['before']}\n"
             f"  what the hole adds: {t['gain']}\n  whom it reaches: {t['blast_radius']}\n"
             f"  preconditions: {t['preconditions']}\n  decided by: {t['evidence']}\n")
    rc = f.get("root_cause") or {}
    if rc.get("file"):
        facts += f"  root cause (red team): {rc['file']}:{rc.get('line')} — {rc.get('text', '')}\n"
    body = (description.rstrip() + "\n\n" + facts + "\n"
            f"หลักฐานจาก red team / Evidence ({f['id']}, severity {f['severity']}):\n"
            + "\n".join("  " + json.dumps(st, ensure_ascii=False) for st in f["steps"]) + "\n"
            f"เงื่อนไขปิดงาน / Done when: `python -m tools.replay_finding {f['id']}` reports CLOSED "
            f"against the deployed QA environment.")
    from core.tools.jira_ops import create_issue_like
    res = create_issue_like(f["issue_key"], summary, body, labels=["security", f["id"]])
    if not res.get("success"):
        return f"[ERROR] could not open the card: {res.get('error')}"
    sp.update_finding(f["id"], fix_card=res["key"], status="fixing",
                      note=f"fix card {res['key']} opened {datetime.now():%Y-%m-%d %H:%M}")
    _ACTIONS.append(f"🛡️ {f['id']} → fix card {res['key']} ({res['url']})")
    return f"[SUCCESS] fix card {res['key']} opened: {res['url']}"


_CARD_FINISHED = ("done", "won't do", "cancelled", "closed", "resolved")


def _close_undelivered_card(card: str, fid: str, note: str) -> str:
    """The fix card of a finding that closed WITHOUT it (the hole went away another way) is closed
    on the board with the reason. SEC-ONODE-23-2 (9 Nov 2026): the backstop was missing only on the
    security stack because Hermes refused its schema history; the Olympus fix closed the replay and
    ONODE-45 sat in To Do asking the team to build what was already there."""
    try:
        from core.tools.jira_ops import add_issue_comment, get_jira_issue, transition_issue
        status = str((get_jira_issue(card) or {}).get("status") or "").strip().lower()
        if status in _CARD_FINISHED:
            return ""
        add_issue_comment(card, f"🛡️ Aegis: {fid} replays CLOSED without this card — closing it, nothing to build.\n\n"
                                f"{note or 'the hole is gone on the deployed system'}")
        res = transition_issue(card, ["Won't Do", "Cancelled", "Done"])
        if res.get("success"):
            try:
                from tools.sync_ticket_status import refresh_one
                refresh_one(card)
            except Exception:  # noqa: BLE001 — the daemon's status sync catches up
                pass
            return f"; fix card {card} → {res.get('to')} (closed without being built)"
        return f"; fix card {card} NOT moved: {res.get('error')}"
    except Exception as e:  # noqa: BLE001 — the board is best-effort; the finding is closed
        return f"; fix card {card} not checked: {str(e)[:80]}"


def close_finding(finding_id: str, note: str = "", card_delivered: bool = False) -> str:
    """Closes ONLY on a CLOSED replay — the attack, re-run against the deployed system. When the
    fix card was not the one that closed it (`card_delivered` False: Aegis closing by hand), the
    card is closed on the board too, unless it is already finished."""
    f = _finding(finding_id)
    verdict, transcript = sp.replay(f["steps"], sp.Session(f["issue_key"]))
    if verdict != sp.CLOSED:
        return (f"[ERROR] ❌ NOT CLOSED — the replay is {verdict.upper()}. "
                + ("The hole is still there: the fix did not work, or is not deployed."
                   if verdict == sp.OPEN else
                   "Some of the evidence still holds — unstable evidence is never a pass.")
                + f"\n{transcript}")
    sp.update_finding(f["id"], status="closed", closed_at=datetime.now().isoformat(timespec="seconds"),
                      note=(note or "") + f" · closed on a CLOSED replay {datetime.now():%Y-%m-%d %H:%M}")
    tail = _close_undelivered_card(f["fix_card"], f["id"], note) if f.get("fix_card") and not card_delivered else ""
    _ACTIONS.append(f"🟢 {f['id']} closed — replay CLOSED{tail}")
    return f"[SUCCESS] 🟢 {f['id']} closed — the replay no longer shows the hole{tail}\n{transcript}"


def dismiss_finding(finding_id: str, reason: str) -> str:
    """A finding that is NOT a hole (SEC-ONODE-15-1: the 5xx needed a stubbed dependency no
    attacker controls): false_positive in every copy, and the fix card it opened — if any — closed
    on Jira with the reason, so the team is not asked to fix what nobody can exploit. Refused for a
    finding the attacker's own steps reproduce: that one is fixed and closed on a CLOSED replay."""
    f = _finding(finding_id)
    reason = (reason or "").strip()
    if len(reason) < 20:
        return ("[ERROR] a dismissal needs a reason a reader can check: what the replay really "
                "shows, and why no outside attacker can cause it")
    # An attacker-reproducible finding whose whole claim is "undocumented", while the delivered
    # contracts design exactly what it shows, is not a hole: it is the red team not having read
    # the later card (SEC-ONODE-16-2, 8 Nov 2026). The citations must be real and named.
    # …and one whose every evidence step is a request the contracts design (no query, no state
    # change shown) — SEC-ONODE-50-1, 9 Nov 2026: "calibration", the page's own heading on a 200
    evidence = [s for s in sp.normalize_steps(f.get("steps") or []) if isinstance(s, dict)
                and not s.get("setup") and s.get("expect")]
    only_requests = bool(evidence) and all(isinstance(s.get("request"), dict) for s in evidence)
    designed = sp.documented_behaviour(f.get("steps") or [], f.get("issue_key"), values=True) \
        if f.get("precondition") == sp.ATTACKER and not f.get("documented_by") \
        and (sp.claims_undocumented(f.get("title"), f.get("impact")) or only_requests) else []
    if designed and not any(c.split(" ", 1)[0] in reason for c in designed):
        return ("[ERROR] the delivered contracts design what this finding shows — name them in the "
                "reason (card and id) so a reader can check: " + "; ".join(designed[:6]))
    # Evidence that rests on what HTTP erases (a header's surrounding whitespace, RFC 9110 §5.5)
    # shows the parser, not the app (SEC-ONODE-42-1, 9 Nov 2026) — dismissable, the reason saying so.
    erased = sp.protocol_normalised(f.get("steps") or [])
    if erased and not re.search(r"whitespace|RFC\s*9110|OWS", reason, re.IGNORECASE):
        return ("[ERROR] the evidence rests on what HTTP strips before the app runs ("
                + "; ".join(erased[:3]) + ") — say so in the reason (whitespace / RFC 9110) so a reader can check")
    if f.get("precondition") == sp.ATTACKER and not designed and not erased:
        held = (f" Your triage says {fr.triage_verdict(f)}: it waits for a person "
                f"(`python -m tools.finding_decide {f['id']} --dismiss \"<reason>\"`)."
                if fr.triage_verdict(f) in ("refuted", "not-security") else "")
        return (f"[ERROR] ❌ NOT A FALSE POSITIVE — {f['id']} replays with the attacker's own steps "
                f"alone (precondition {sp.ATTACKER}). A hole an outsider can reproduce is fixed and "
                f"closed on a CLOSED replay, never dismissed by an agent.{held}")
    if f.get("status") in ("closed", "false_positive"):
        return f"[ERROR] {f['id']} is already {f['status']}"
    stamp = datetime.now()
    sp.update_finding(f["id"], status="false_positive", closed_at=stamp.isoformat(timespec="seconds"),
                      note=f"dismissed {stamp:%Y-%m-%d %H:%M} as false positive: {reason}")
    card, tail = f.get("fix_card"), ""
    if card:
        from core.tools.jira_ops import add_issue_comment, transition_issue
        add_issue_comment(card, f"🛡️ Aegis: {f['id']} เป็น false positive — ปิดการ์ดโดยไม่แก้โค้ด / "
                                f"closed without a code change.\n\n{reason}")
        res = transition_issue(card, ["Won't Do", "Cancelled", "Done"])
        if res.get("success"):
            tail = f"; fix card {card} → {res.get('to')}"
            try:
                from tools.sync_ticket_status import refresh_one
                refresh_one(card)
            except Exception as e:  # noqa: BLE001 — the daemon's status sync catches up
                tail += f" (KB status not refreshed: {str(e)[:80]})"
        else:
            tail = f"; fix card {card} NOT moved: {res.get('error')}"
    _ACTIONS.append(f"⚪ {f['id']} dismissed — false positive{tail}")
    return f"[SUCCESS] ⚪ {f['id']} dismissed as false positive{tail}"


from core.tools.apollo_client import ask_apollo  # noqa: E402
from core.tools.neo4j_ops import trace_code_impact  # noqa: E402

TOOLS = {
    "list_findings": list_findings,
    "replay_finding": replay_finding,
    "triage_finding": triage_finding,
    "get_contract": get_contract,
    "read_source": read_source,
    "ask_apollo": ask_apollo,
    "trace_code_impact": trace_code_impact,
    "open_fix_card": open_fix_card,
    "close_finding": close_finding,
    "dismiss_finding": dismiss_finding,
}

from core.guard_runtime import run_tool  # noqa: E402


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    try:
        raw = str(TOOLS[tool_name](**(args or {})))
        return {"success": is_success_output(raw), "output": raw}
    except (sp.Refused, KeyError) as e:
        return {"success": False, "output": f"⛔ {e}"}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT
# ==============================================================================
def _load_skills() -> dict:
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    out = {}
    for f in os.listdir(d):
        if f.endswith(".md"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                out[f] = fh.read().replace("\r\n", "\n").strip()
    return out


_SKILLS = _load_skills()

from core.roles import prompt_head as _prompt_head  # noqa: E402
_ROLE_HEAD = _prompt_head("Aegis")

SYSTEM_PROMPT = _ROLE_HEAD + "\n\n" + _SKILLS["10-defense-playbook.md"] + """

*** 🛠️ TOOLS ***
1. `list_findings(issue_key=None, status=None)` — the red team's findings (status open / triaged /
   refuted (held for a person) / fixing / closed / false_positive).
2. `replay_finding(finding_id)` — re-run the attack now: OPEN / CLOSED / INCONCLUSIVE + transcript.
3. `triage_finding(finding_id, verdict, severity, input_controller, before, gain, blast_radius,
   preconditions, reason, evidence, would_need=None, would_give=None)` — the second check. Write the
   five facts FIRST, each one short sentence, then the verdict that follows from them:
     input_controller  who really supplies the input, and how far the system trusts them
     before            what that party can already do WITHOUT the hole, by a path the design gives
                       them — look for their other powers in the code and the contracts
     gain              what the hole adds to `before`; write `nothing` when it adds nothing
     blast_radius      other-tenants | other-users | operator (the business: its money, records,
                       reconciliation, service) | own (only the attacker's own data) | none
     preconditions     what must be true first (a role, a setting, a race, another defect), or none
   verdict: confirmed (every step read, a real gain that reaches someone else, nothing refutes it) · primitive (real, but needs
   another defect: give would_need + would_give) · refuted (a control stops it, the premise is wrong,
   or the gain is nothing) · not-security (real behaviour, no security effect) · unclear (a deciding
   step cannot be read — name it). evidence = the `file.ts:LINE` that decides (read_source), or a
   contract obligation `<CARD> <ID>` (e.g. ONODE-29 E12); it is checked. severity on this scale
   (for refuted / not-security: what it would be if it were true):
   """ + fr.SEVERITY_SCALE.replace("\n", "\n   ") + """
   A wrong `refuted` hides a hole from the owners; a wrong `confirmed` costs them a card. A card
   opens only on `confirmed`. A refuted finding the attacker's own steps reproduce waits for a person.
4. `get_contract(issue_key)` — the design contract the code was built from.
5. `read_source(issue_key, path="")` — a file of the project's main; no path = list the files.
6. `ask_apollo(question)` / `trace_code_impact(target)` — the KB: where the code is, who calls it,
   which tests guard it.
7. `open_fix_card(finding_id, summary, description)` — ONE card per finding (see the sections).
8. `close_finding(finding_id, note="")` — closes only if the replay is CLOSED.
9. `task_complete(summary)` — what you triaged, the defense you designed, cards opened, closed.

*** ⚠️ PROTOCOL ***
One action per turn, as strict JSON, and wait for its result:
{ "action": "replay_finding", "args": { "finding_id": "SEC-ONODE-8-1" } }
"""


# ==============================================================================
# 🧭 THE LOOP (core/loop_graph.py)
# ==============================================================================
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ("history", "no_action_turns", "max_no_action")
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    return _checkpoint_state("aegis", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    history = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task}]
    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    step = st["step"]
    max_steps = st["max_steps"]
    _advance = True
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        from core.history_trim import compact_history
        history = compact_history(history, agent="Aegis")
        try:
            content = query_qwen_with_retry(history, agent="Aegis", think=False)
        except LLMQueryError as e:
            raise Halt(f"LLM query failed after retries: {e}")
        print(f"🤖 Aegis: {content[:120]}...")
        tool_calls = _extract_all_jsons(sanitize_json_input(content))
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
        action, args = call.get("action"), call.get("args", {}) or {}
        if action == "task_complete":
            raise Done(args.get("summary", "Done"))
        if action not in TOOLS:
            out = f"❌ Error: Tool '{action}' not found."
        else:
            print(f"🔧 Executing: {action}")
            out = run_tool("Aegis", action, args, execute_tool_dynamic, step=step,
                           max_steps=max_steps)["output"]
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


def run_aegis_task(task: str, max_steps: int = 30, job_id: str = None, resume: bool = False, follow_up: str = ""):
    settings.CURRENT_AGENT_NAME = "Aegis"
    from core.agent_context import tag_run_from_task
    m = re.search(r"SEC-([A-Z][A-Z0-9]+-\d+)", task or "") or re.search(rf"({TICKET_KEY})", task or "")
    tag_run_from_task(m.group(1) if m else task)
    _ACTIONS.clear()
    job_id = job_id or f"aegis_{uuid.uuid4().hex[:8]}"
    final = _run_loop(agent="aegis", job_id=job_id, max_steps=max_steps, task=task,
                      state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                      initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                      resume_hint=f"run_aegis_task(task, job_id={job_id!r}, resume=True)")
    tail = "\n\nThis round:\n" + ("\n".join(f"  {a}" for a in _ACTIONS) or "  (no card opened, nothing closed)")
    if "refused" in final:
        return final["refused"]
    if final.get("done"):
        return str(final.get("result")) + tail
    if final.get("halted"):
        return None
    return "❌ Aegis ran out of steps." + tail


if __name__ == "__main__":
    print(run_aegis_task(" ".join(sys.argv[1:]) or "Defend against the open findings"))
