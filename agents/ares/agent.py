"""Ares — the red team. Attacks a card's QA deployment and records only what it can replay.

Every request goes through core/security_probe.py (target allowlist, probe budget, read-only DB,
replay-before-record); this file is the loop and the tool surface the model sees.
"""
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime
from typing import Any, Dict

import core.network_fix  # noqa: F401
from core.config import settings
from core.llm_client import LLMQueryError, query_qwen_with_retry
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input
from core.parser import shown_unreadable, why_no_action
from core.ticket_key import TICKET_KEY
from core.tool_result import is_success_output
from core import security_probe as sp
from core import finding_record as fr

logger = logging.getLogger("Ares")

_SESSION: "sp.Session | None" = None      # one per run — its request id scopes its stubs
_RECORDED: list = []                      # findings recorded in this run (for the summary)


def _session() -> "sp.Session":
    if _SESSION is None:
        raise sp.Refused("no target session — run Ares through run_ares_task(<KEY>)")
    return _SESSION


# ==============================================================================
# 🛠️ TOOLS
# ==============================================================================
def get_attack_surface(issue_key: str = None) -> str:
    """Everything the project ships (contracts on main) + this card's contract, as the model reads it."""
    s = _session()
    key = (issue_key or s.issue_key).strip().upper()
    from core.contract_store import contract_from_git, delivered_contracts
    contracts = {k: c for k, c, _t in delivered_contracts(key)}
    card = contract_from_git(key)
    if card:
        contracts[key] = card
    if not contracts:
        return f"[ERROR] no design contract found for {key} or its project — nothing to map"
    lines = [f"🎯 Target: {s.t['base']}  (stub server: {s.t.get('mock') or 'none'} · "
             f"db: {'readable' if s.t.get('db') else 'not available'}) · probes left: "
             f"{s.max_probes - s.used}", f"The card under attack: {key}", ""]
    decided = fr.decided_brief(key, sp.load_findings())
    if decided:
        lines += [decided, ""]
    for k in sorted(contracts, key=lambda x: (x != key, x)):
        c = contracts[k]
        lines.append(f"## {k}{'  ← THIS CARD' if k == key else ''}: {c.get('summary', '')}")
        for ep in c.get("endpoints") or []:
            if isinstance(ep, dict):
                lines.append(f"- {ep.get('method', '?')} {ep.get('path', '?')}  request: "
                             f"{json.dumps(ep.get('request', c.get('request')), ensure_ascii=False)[:400]}")
        from core.test_obligations import id_of
        for i, r in enumerate(c.get("business_rules") or []):
            lines.append(f"  {id_of(c, 'business_rules', i)}. {str(r)[:220]}")
        for i, e in enumerate(c.get("error_contract") or []):
            if isinstance(e, dict):
                lines.append(f"  {id_of(c, 'error_contract', i)}. {str(e.get('condition'))[:140]} → {e.get('status')} "
                             f"{json.dumps(e.get('body'), ensure_ascii=False)[:120]}")
        if c.get("schema_changes"):
            lines.append(f"  tables: {' | '.join(str(x)[:160] for x in c['schema_changes'])}")
        lines.append("")
    return "\n".join(lines)[:12000]


def probe(method: str, path: str, body=None, headers: Dict = None, repeat: int = 1,
          stub: Dict = None, find: str = None) -> str:
    """One request (or a short burst) to the declared QA target — optionally arming the external
    service's answer first, so one attack is one step (round 2 spent half its 40 steps arming).
    The answer shows the body's start plus every place a payload (or `find`) came back — raw or
    escaped — with the text around it, however deep in the page."""
    from core.security_probe import payload_needles, shown_body
    needles = payload_needles(path, body, headers, find)
    s = _session()
    armed = ""
    if stub:
        armed = s.arm(stub.get("method", "POST"), stub["path"], stub.get("status", 200),
                      stub.get("body")) + " · "
    res = s.request(method, path, body, headers, repeat)
    _LAST_RESPONSE.update({"request": f"{method.upper()} {path}", "status": res[-1]["status"],
                           "body": str(res[-1]["body"] or "")})
    if armed and len(res) == 1:
        return (f"[SUCCESS] {armed}{method.upper()} {path} → {res[0]['status']} "
                f"{json.dumps(res[0]['headers'])}\n{shown_body(res[0]['body'], needles)}\n"
                f"(probes left: {s.max_probes - s.used})")
    if len(res) == 1:
        r = res[0]
        return (f"[SUCCESS] {method.upper()} {path} → {r['status']} {json.dumps(r['headers'])}\n"
                f"{shown_body(r['body'], needles)}\n(probes left: {s.max_probes - s.used})")
    statuses = [r["status"] for r in res]
    return (f"[SUCCESS] {method.upper()} {path} ×{len(res)} → statuses {statuses}\nlast body: "
            f"{shown_body(res[-1]['body'], needles, head=800)}\n(probes left: {s.max_probes - s.used})")


_LAST_RESPONSE: Dict[str, Any] = {}


def read_response(start: int = 0, length: int = 4000, find=None) -> str:
    """Read more of the LAST probe's answer — no new request, no probe spent. ONODE-53 r3 (10 Nov
    2026): reading one page's inline script took 38 of 54 probes (one GET per `find`, one of them
    sent 14 times)."""
    from core.security_probe import shown_body
    body = _LAST_RESPONSE.get("body")
    if body is None:
        return "❌ read_response: no probe has answered yet this round — probe first."
    try:
        start, length = max(0, int(start or 0)), max(1, min(20000, int(length or 4000)))
    except (TypeError, ValueError):
        return "❌ read_response: start and length are numbers."
    head = (f"[SUCCESS] {_LAST_RESPONSE.get('request')} → {_LAST_RESPONSE.get('status')} · "
            f"chars {start}..{min(len(body), start + length)} of {len(body)} (no probe spent)\n")
    text = body[start:start + length]
    if find is not None:
        needles = [str(f) for f in (find if isinstance(find, (list, tuple)) else [find]) if str(f)]
        where = "\n".join(ln for ln in shown_body(body, needles, head=0).splitlines()
                          if ln and not ln.startswith("… ["))   # the needle lines, not the empty head
        return head + text + "\n" + where
    return head + text


def arm_stub(method: str, path: str, status: int, body=None) -> str:
    """Make the external service (MockServer) answer YOUR next calls this way."""
    return "[SUCCESS] " + _session().arm(method, path, status, body)


def query_db(sql: str) -> str:
    """One read-only SELECT on the QA database — evidence of side effects."""
    rows = _session().sql(sql)
    return "[SUCCESS] " + json.dumps(rows, ensure_ascii=False, default=str)[:3000]


def _flat(body, prefix=""):
    """(key, value) pairs of a JSON body, nested keys by their own name."""
    if isinstance(body, dict):
        for k, v in body.items():
            if isinstance(v, (dict, list)):
                yield from _flat(v, k)
            else:
                yield str(k), v
    elif isinstance(body, list):
        for v in body:
            yield from _flat(v, prefix)


def read_source(path: str = "") -> str:
    """A file of the attacked project's main, with line numbers (no path = its file list)."""
    return fr.read_project_source(_session().issue_key, path)


def record_finding(title: str, severity: str, category: str, endpoint: str, impact: str,
                   steps: list, attacker: str = None, missing_control: str = None, root_cause: str = None,
                   gain: str = None, blast_radius: str = None, documented_by: list = None,
                   new_evidence: str = None) -> str:
    """Store a hole: name attacker, missing_control, root_cause (file:line), gain and blast_radius; the steps are replayed from scratch first."""
    s = _session()
    steps = sp.normalize_steps(steps) if isinstance(steps, list) else steps
    severity = str(severity or "").lower().strip()
    if severity not in sp.SEVERITIES:
        return f"[ERROR] severity must be one of {sp.SEVERITIES}"
    if not isinstance(steps, list) or not steps:
        return "[ERROR] steps must be a non-empty list of replayable steps (see the tool description)"
    # The candidate gate (12 Dec 2026, after cloudflare/security-audit-skill): before a replay is
    # spent, the finding names who attacks, the control that is missing, the line of code that should
    # have refused it, what it adds to what the attacker could already do, and whom it reaches. All
    # five of Ares's false positives (SEC-ONODE-15-1, 16-2, 32-1, 42-1, 50-1) gave an outsider nothing.
    problems, norm = fr.check_candidate(s.issue_key, category, endpoint, attacker, missing_control,
                                        root_cause, gain, blast_radius, steps)
    if problems:
        return ("[ERROR] ❌ NOT RECORDED — a finding names a boundary and a result:\n- " + "\n- ".join(problems))
    category, fp = norm["category"], norm["fingerprint"]
    # The same root cause is one finding in every run: open → not twice; dismissed → not again
    # unless the dismissal did not consider what you now show; closed → a regression of it.
    seen, prev = fr.prior(fp, sp.load_findings())
    if seen == "open":
        return f"[SUCCESS] already recorded as {prev['id']} [{fp}] — not stored twice"
    if seen == "dismissed" and len(str(new_evidence or "").strip()) < 30:
        return (f"[ERROR] ❌ NOT RECORDED — this root cause [{fp}] was dismissed as {prev['id']}: "
                f"{str(prev.get('note') or '')[:400]}\nRecord it again only with what that dismissal did not "
                f"consider: pass new_evidence=\"<what is new, in a sentence or two>\".")
    # An id a stub HANDS the system (the gateway's txn_id) is stored by it: a constant collides with
    # the row the previous replay left, and every later replay answers from that collision.
    # SEC-ONODE-14-1 (8 Nov 2026): the arm's txn_id was "txn-replay-9"; after the fix the replay
    # read CLOSED because even the FIRST purchase got 409 — evidence of nothing.
    # (a request step's `stub` was made an `arm` step above, so it is judged here too —
    # SEC-ONODE-16-2's "txn-zq1" rode in a stub)
    const_ids = sorted({f"{k}={v}" for st in steps if isinstance(st, dict) and isinstance(st.get("arm"), dict)
                        for k, v in _flat(st["arm"].get("body")) if re.search(r"(^|_)id$", k, re.I)
                        and isinstance(v, str) and v and "{{run}}" not in v})
    if const_ids:
        return (f"[ERROR] ❌ NOT RECORDED — an `arm` step hands the system a constant id ({', '.join(const_ids)}). "
                f"The system stores it, so the next replay collides with the row this one leaves and "
                f"answers from that collision. Put {{{{run}}}} in it (e.g. \"txn-{{{{run}}}}\").")
    if any("sql" in st and "{{run}}" not in str(st.get("sql")) for st in steps if isinstance(st, dict)):
        return ("[ERROR] ❌ NOT RECORDED — a `sql` step judges rows by a value the steps create, so "
                "that value must be fresh on every replay: put {{run}} in it (e.g. plate "
                "\"Z{{run}}\" and the same in the query). A constant drifts — every replay adds "
                "another row and the count stops meaning anything.")
    try:
        if steps and all(isinstance(x, dict) and (x.get("setup") or not x.get("expect")) for x in steps):
            return ("❌ NOT RECORDED — every expectation is marked setup; at least one step must show the hole "
                    "(the status / body / row an attacker should not get).")
        # Two or more deciding steps: say which ones ARE the hole. The replay after the fix closes
        # only when every deciding step stops holding, so a step that holds before AND after (the
        # limiter firing for the same key, the victim's row existing) left unmarked keeps a fixed
        # hole INCONCLUSIVE forever. SEC-ONODE-23-1, SEC-ONODE-29-1, SEC-ONODE-32-2 (7–8 Nov 2026):
        # each needed a person to re-label a step after its fix card passed QA.
        deciding = [i for i, x in enumerate(steps, 1)
                    if isinstance(x, dict) and x.get("expect") and not x.get("setup")]
        unlabeled = [i for i in deciding if not steps[i - 1].get("evidence")]
        if len(deciding) > 1 and unlabeled:
            return (f"❌ NOT RECORDED — steps {deciding} all decide the verdict. Mark each step that IS the "
                    f"hole `\"evidence\": true` (it must STOP holding once the hole is fixed: the bypass "
                    f"answering 200, the leaked value appearing) and every step that should still hold "
                    f"after the fix `\"setup\": true` (the scene, and controls that already work — e.g. "
                    f"the limiter refusing the SAME key). Unlabeled: {unlabeled}.")
        verdict, transcript = sp.replay(steps, s)
    except sp.Refused as e:
        return f"[ERROR] replay refused: {e}"
    if verdict != sp.OPEN:
        return (f"[ERROR] ❌ NOT RECORDED — replay was {verdict.upper()}: every `expect` must hold "
                "(and at least one must exist). A finding that does not reproduce is a "
                f"hypothesis. Replay:\n{transcript}")
    # WHO can perform these steps? A replay proves the effect, not that an attacker can cause it.
    # Arming a stub is controlling a dependency — no real attacker can make the payment gateway
    # answer 500. SEC-ONODE-15-1 "proved" a DoS that way: the breaker opened after five stubbed
    # 500s, which is exactly what a breaker is for (false positive; ONODE-20 opened for nothing).
    # Is what the evidence shows the DESIGN? Every delivered contract counts — behaviour accretes
    # card by card, and the attack surface is cut at 12000 characters.
    erased = sp.protocol_normalised(steps)
    if erased:
        return ("[ERROR] ❌ NOT RECORDED — the evidence differs only in what HTTP erases: "
                + "; ".join(erased[:4]) + ". Leading/trailing whitespace is not part of a header value "
                "(RFC 9110 §5.5) and every HTTP parser strips it before the app runs, so the app saw "
                "the ordinary value. Show the effect with a value whose CONTENT differs, or drop it.")
    claims = sp.claims_undocumented(title, impact)
    cites = sp.documented_behaviour(steps, s.issue_key, values=claims)
    if cites and claims:
        return ("[ERROR] ❌ NOT RECORDED — DESIGNED BEHAVIOUR: the finding calls this undocumented, but "
                "the project's delivered contracts design it:\n  - " + "\n  - ".join(cites[:6]) +
                "\nA later card's contract changed the behaviour on purpose. Drop the finding — or, if "
                "the designed behaviour itself is exploitable (an oracle, a leak), say so without "
                "calling it undocumented and pass documented_by=[those ids].")
    if cites and not documented_by:
        return ("[ERROR] ❌ NOT RECORDED — DESIGNED BEHAVIOUR: the evidence is a response the "
                "contracts declare:\n  - " + "\n  - ".join(cites[:6]) +
                "\nThe system doing what its design says is not a hole by itself. If the design IS "
                "the hole (e.g. the declared 409 tells an outsider which txn_ids exist), record "
                "again with documented_by=[the ids above] and an impact saying why the design is "
                "exploitable; otherwise drop it.")
    precondition, why = sp.reachability(steps, s)
    if precondition == sp.DEPENDENCY and sp.proves_unavailability(steps):
        return ("[ERROR] ❌ NOT RECORDED — the effect needs the dependency to FAIL (it disappears "
                "when the `arm` steps are removed) and what it shows is the service refusing work "
                "(5xx/429). Failing closed when a dependency fails is resilience behaviour, not a "
                "vulnerability. Record an availability finding only when requests ANYONE can send "
                f"cause it on their own. {why}")
    n = 1 + sum(1 for f in sp.load_findings() if f.get("issue_key") == s.issue_key)
    finding = {"record_v": fr.RECORD_V, "id": f"SEC-{s.issue_key}-{n}", "issue_key": s.issue_key, "title": title,
               "severity": severity, "category": category, "endpoint": endpoint,
               "impact": impact, "steps": steps, "status": "open",
               # attacker = requests anyone can send cause it; dependency_misbehaves = it needs
               # a dependency to answer wrongly (a trust-boundary bug, e.g. SEC-ONODE-8-1)
               "precondition": precondition,
               "fingerprint": fp, "attacker": str(attacker).strip(), "missing_control": str(missing_control).strip(),
               "root_cause": norm["root_cause"], "gain": str(gain).strip(), "blast_radius": norm["blast_radius"],
               **({"documented_by": ([documented_by] if isinstance(documented_by, str)
                                     else [str(x) for x in documented_by])} if documented_by else {}),
               **({"regression_of": prev["id"]} if seen == "closed" else {}),
               **({"reconsiders": prev["id"], "new_evidence": str(new_evidence).strip()} if seen == "dismissed" else {}),
               "found_at": datetime.now().isoformat(timespec="seconds"),
               "target": s.t["base"], "replay": transcript}
    errs = fr.schema_errors(finding)
    if errs:   # our own construction is wrong — loud, never stored half-shaped
        return "[ERROR] the finding does not match core/schemas/security_finding.schema.json: " + "; ".join(errs)
    where = sp.store_finding(finding)
    _RECORDED.append(finding)
    tail = f" — a regression of closed {prev['id']}" if seen == "closed" else ""
    return f"[SUCCESS] 🔴 {finding['id']} recorded ({severity}) [{fp}] — reproduced on replay{tail}; {where}"


from core.tools.apollo_client import ask_apollo  # noqa: E402

TOOLS = {
    "get_attack_surface": get_attack_surface,
    "ask_apollo": ask_apollo,
    "read_source": read_source,
    "probe": probe,
    "read_response": read_response,
    "arm_stub": arm_stub,
    "query_db": query_db,
    "record_finding": record_finding,
}

from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    try:
        raw = str(TOOLS[tool_name](**(args or {})))
        return {"success": is_success_output(raw), "output": raw}
    except sp.Refused as e:
        return {"success": False, "output": f"⛔ REFUSED: {e}"}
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
_ROLE_HEAD = _prompt_head("Ares")

# How the model SPEAKS an action. Text = one JSON object the parser digs out of the reply; native
# (ARES_TOOL_MODE=native, core/tool_schema.py) = the provider's own tool call, which arrives
# structured — no markup to translate. Ares is where the text channel failed most: 89 of 1,565
# recorded replies were unreadable (4–16 Nov 2026) and 8 of 28 rounds ended stalled on them.
from core.tool_schema import tool_mode as _tool_mode  # noqa: E402

_PROTOCOL_TEXT = """*** ⚠️ PROTOCOL ***
One action per turn, as strict JSON, and wait for its result:
{ "action": "probe", "args": { "method": "GET", "path": "/passes/1" } }
"""
_PROTOCOL_NATIVE = """*** ⚠️ PROTOCOL ***
One tool call per turn, through the tool-calling interface, and wait for its result. Pass each
argument as its own JSON value (a `body` that is an object goes as an object, not as a string).
Never write tool-call markup or an action as text in your reply.
"""
_PROTOCOL = _PROTOCOL_NATIVE if _tool_mode("Ares") == "native" else _PROTOCOL_TEXT

SYSTEM_PROMPT = _ROLE_HEAD + "\n\n" + _SKILLS["10-attack-playbook.md"] + """

*** 🛠️ TOOLS ***
1. `get_attack_surface(issue_key=None)` — every shipped endpoint, request shape, rule and declared
   error of the project, the card under attack first. Call it once, first.
2. `ask_apollo(question)` — the knowledge base: code behind an endpoint, what changed, past issues.
   `read_source(path="")` — a file of the attacked project's main WITH line numbers (no path = the
   file list). Read the handler before you record: a finding cites the line that should refuse it.
3. `probe(method, path, body=None, headers=None, repeat=1, stub=None, find=None)` — one request (or a burst
   of up to 20) to the QA target. `path` only, e.g. "/passes/7". `body` is a JSON object (or a raw
   string to send malformed input). `stub` arms the external service FIRST, in the same step:
   {"method": "POST", "path": "/charge", "status": 200, "body": {"status": "DECLINED"}}.
   The answer shows the body's first 2000 chars and, however deep in the page, every place your
   payload came back (raw, HTML- or JSON-escaped) with the text around it — or that it did not.
   Payload-looking values are found for you; `find` names any other string to look for.
   A LONG value is never typed out: write `{{repeat:A:5000}}` where it goes (path, body, header or
   stub) and it is sent as "A" × 5000 — in the probe and in a recorded step's replay alike. A
   reply that types a long run is cut at the output limit and nothing runs.
   `read_response(start=0, length=4000, find=None)` — read more of the LAST probe's answer (a page's
   script, a long JSON) with no new request and no probe spent; `find` shows where strings sit.
   Never re-send a request only to read more of what it already answered.
4. `arm_stub(method, path, status, body=None)` — make the external service (e.g. the payment
   gateway at "/charge") answer your own following requests with this status/body. Arming the
   same method+path again REPLACES the previous answer. Stubs match your session's X-Request-Id,
   which every probe sends for you — do not send your own (it is replaced), or the app would reach
   the gateway with an id no stub answers and you would read the 502 as a finding.
5. `query_db(sql)` — one read-only SELECT on the QA database.
6. `record_finding(title, severity, category, endpoint, impact, steps, attacker, missing_control,
   root_cause, gain, blast_radius, documented_by=None, new_evidence=None)` — store a CONFIRMED hole.
   Before anything is replayed it must name a boundary and a result (all five are checked):
     attacker        who sends it and what they control ("anyone, no account; controls the body")
     missing_control the check that is absent or wrong
     root_cause      "src/routes/passes.ts:168 — <what that line does wrong>", a line you READ with
                     read_source; it is checked against the project's main
     gain            what this adds to what the attacker could ALREADY do by a path the design gives
                     them. "nothing" is not a finding (SEC-ONODE-32-1: a buyer reading the txn_id of
                     their own charge — their receipt)
     blast_radius    other-users | other-tenants | operator (the business: its money, internals, service)
   `category` is one attack class: """ + ", ".join(fr.CATEGORIES) + """.
   The finding gets a fingerprint (project | class | endpoint | root-cause file): a root cause already
   open is not stored twice, and one the attack surface lists as DISMISSED is refused unless
   new_evidence says what that dismissal did not consider.
   Evidence that a delivered contract DESIGNS (a declared error, a declared
   value) is refused unless documented_by names those ids and the impact says why the design
   itself is exploitable; never call designed behaviour "undocumented" — later cards change it.
   `steps` is a list replayed from scratch before anything is stored:
     {"arm": {"method": "POST", "path": "/charge", "status": 200, "body": {"status": "DECLINED"}}}
     {"request": {"method": "POST", "path": "/passes", "body": {...}},
      "expect": {"status": 201, "body_contains": "ACTIVE"}}
     {"sql": "SELECT count(*) FROM passes WHERE plate = 'X1'", "expect": {"value": 1}}
   Every `expect` must hold on replay. Anything you query must be keyed on a value the steps
   create with `{{run}}` in it — replaced by a fresh token on EVERY replay — e.g. plate
   "Z{{run}}" in the request and `WHERE plate = 'Z{{run}}'` in the sql (keep the plate ≤ 10
   chars). A constant is refused: each replay would add another row.
7. `task_complete(summary)` — finish: what you attacked, what held, what you recorded.

""" + _PROTOCOL


# ==============================================================================
# 🧭 THE LOOP (core/loop_graph.py — same runtime as every agent)
# ==============================================================================
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ("history", "no_action_turns", "max_no_action")
_LONG_VALUE_HINT = ('Write {{repeat:A:5000}} where the long value goes — it is sent as "A" × 5000 '
                    "(any text, any count).")
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    return _checkpoint_state("ares", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    history = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task}]
    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


record_finding.schema_required = ("attacker", "missing_control", "root_cause", "gain", "blast_radius")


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
        history = compact_history(history, agent="Ares")
        try:
            from core.tool_schema import native_tools
            content = query_qwen_with_retry(history, agent="Ares", think=False,
                                            tools=native_tools("Ares", TOOLS))
        except LLMQueryError as e:
            raise Halt(f"LLM query failed after retries: {e}")
        print(f"🤖 Ares: {content[:120]}...")
        tool_calls = _extract_all_jsons(sanitize_json_input(content))
        if not tool_calls:
            # the reply goes back with its long runs folded: three copies of a 24,000-character
            # run in the history are what the next reply is written from
            history.append({"role": "assistant", "content": shown_unreadable(content)})
            no_action_turns += 1
            why = why_no_action(content, long_value_hint=_LONG_VALUE_HINT)
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the round")
                raise Done(f"❌ Stalled: {no_action_turns} turns with no action JSON ({why[:160]}) "
                           f"Last reply:\n{shown_unreadable(content)[:1500]}")
            left = max_no_action - no_action_turns
            history.append({"role": "user", "content": why + (
                f"\n(Unreadable reply {no_action_turns} in a row — {left} more and the round ends "
                f"with nothing you confirmed recorded.)" if no_action_turns > 1 else "")})
            print(f"↩️ {why[:200]}")
            raise Next()
        no_action_turns = 0
        call = tool_calls[0]                       # one action per turn — extras are not run
        action, args = call.get("action"), call.get("args", {}) or {}
        if action == "task_complete":
            raise Done(args.get("summary", "Done"))
        if action not in TOOLS:
            out = f"❌ Error: Tool '{action}' not found."
        else:
            print(f"🔧 Executing: {action}")
            out = run_tool("Ares", action, args, execute_tool_dynamic, step=step,
                           max_steps=max_steps)["output"]
        print(f"📄 Result: {out[:240]}")
        left = max_steps - (step + 1)
        if left <= 5:
            # round 2 confirmed a hole and ran out of steps attacking the next thing
            out += (f"\n⏳ {left} step(s) left — record every hole you have CONFIRMED now with "
                    f"record_finding, then task_complete. Start no new attack.")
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


def run_ares_task(task: str, max_steps: int = 60, job_id: str = None, resume: bool = False, follow_up: str = ""):
    """A red-team round. The card key in `task` picks the project and its declared target."""
    global _SESSION
    settings.CURRENT_AGENT_NAME = "Ares"
    m = re.search(rf"({TICKET_KEY})", task or "")
    if not m:
        return "⛔ Ares refused: name the card to attack (e.g. 'Attack ONODE-8')."
    key = m.group(1)
    try:
        _SESSION = sp.Session(key)
    except sp.Refused as e:
        sp.record_round(key, job_id or "", sp.REFUSED, 0, 0, [], str(e))
        return f"⛔ Ares refused: {e}"
    _RECORDED.clear()
    # token rows carry the card and a run id: untagged, Ares's first three rounds (1.76M tokens)
    # were invisible to the dashboard's card/project filters and RUN_TOKEN_CAP had no run to cap
    from core.agent_context import tag_run_from_task
    tag_run_from_task(task)
    job_id = job_id or f"ares_{uuid.uuid4().hex[:8]}"
    print(f"🔴 Ares → {key} at {_SESSION.t['base']} (budget {_SESSION.max_probes} probes)")
    final = _run_loop(agent="ares", job_id=job_id, max_steps=max_steps, task=task,
                      state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                      initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                      resume_hint=f"run_ares_task(task, job_id={job_id!r}, resume=True)")
    _SESSION.clear_stubs()
    rec = "\n".join(f"  🔴 {f['id']} [{f['severity']}] {f['title']}" for f in _RECORDED) or "  (none)"
    tail = f"\n\nFindings recorded this round ({len(_RECORDED)}, probes used {_SESSION.used}):\n{rec}"
    result = str(final.get("result") or "")
    if "refused" in final:
        outcome, detail = sp.REFUSED, str(final["refused"])
    elif final.get("done"):
        outcome = sp.STALLED if result.startswith("❌ Stalled") else sp.FINISHED
        detail = result.split(" Last reply:")[0] if outcome == sp.STALLED else ""
    elif final.get("halted"):
        outcome, detail = sp.HALTED, str(final.get("halted"))
    else:
        outcome, detail = sp.OUT_OF_STEPS, ""
    # what the round DID, for whoever reads "0 findings" next (the chain, the nightly, a person)
    row = sp.record_round(key, job_id, outcome, _SESSION.used, int(final.get("step") or 0),
                          [f["id"] for f in _RECORDED], detail)
    gap = sp.round_gap(row)
    tail += f"\nARES ROUND: {outcome} · probes {_SESSION.used} · findings {len(_RECORDED)}" + (
        f"\n⚠️ NOT A CLEAN RESULT — {gap}" if gap else "")
    if "refused" in final:
        return final["refused"]
    if final.get("done"):
        return result + tail
    if final.get("halted"):
        return None
    return "❌ Ares ran out of steps." + tail


if __name__ == "__main__":
    print(run_ares_task(" ".join(sys.argv[1:]) or "Attack ONODE-8"))
