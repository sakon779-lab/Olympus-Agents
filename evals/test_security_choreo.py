# -*- coding: utf-8 -*-
"""Ares and Aegis in the choreography + the nightly security round — no LLM, no network.

tests.passed → Ares (per-card policy, own process, own token cap) → security.finding per NEW
finding → Aegis (own process) → fix card → design.requested only where security.auto_fix.
Nightly: every closed finding replayed (OPEN = reopened), one sweep per opted-in project.
"""
import os
import sys
import tempfile
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"
import a2a.choreography as ch  # noqa: E402
import core.roles as roles  # noqa: E402
import core.security_probe as sp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


ev = lambda t, p: {"type": t, "payload": p}  # noqa: E731
orig = {"declared": roles.declared_project, "targets": sp.targets_for, "load": sp.load_findings,
        "update": sp.update_finding, "run": ch.run_agent_process}
PROJECT = {}
FINDINGS = []
roles.declared_project = lambda key: PROJECT
sp.load_findings = lambda: [dict(f) for f in FINDINGS]
try:
    print("== 1. the policy, from the project's own declaration ==")
    sp.targets_for = lambda key: {"base": "http://localhost:8006"}
    PROJECT.clear()
    check("undeclared + a target → per-card (nightly sweep on)", sp.red_team_policy("X-1") == {"mode": "per-card", "auto_fix": False, "nightly_sweep": True})
    PROJECT["security"] = {"red_team": "per-card", "nightly_sweep": False}
    check("per-card with nightly_sweep: false — attacks per card, left out of the sweep",
          sp.red_team_policy("X-1") == {"mode": "per-card", "auto_fix": False, "nightly_sweep": False})
    PROJECT.pop("security", None)

    def no_target(key):
        raise sp.Refused("no target")
    sp.targets_for = no_target
    check("undeclared + no target → off (never guessed)", sp.red_team_policy("X-1")["mode"] == "off")
    PROJECT["security"] = {"red_team": "nightly", "auto_fix": True}
    check("declared nightly + auto_fix: true = every severity",
          sp.red_team_policy("X-1") == {"mode": "nightly", "auto_fix": "info", "nightly_sweep": True})
    PROJECT["security"] = {"red_team": "per-card", "auto_fix": "High"}
    check("auto_fix: a severity name = that severity and above", sp.red_team_policy("X-1")["auto_fix"] == "high")
    PROJECT["security"] = {"red_team": "per-card", "auto_fix": "urgent"}
    try:
        sp.red_team_policy("X-1")
        check("an unknown auto_fix is loud", False)
    except ValueError:
        check("an unknown auto_fix is loud", True)
    pol = {"auto_fix": "high"}
    A = {"severity": "high", "precondition": sp.ATTACKER}
    check("decision: high under 'high' starts", sp.auto_fix_decision(pol, A)[0] is True)
    check("…critical too", sp.auto_fix_decision(pol, dict(A, severity="critical"))[0] is True)
    ok, why = sp.auto_fix_decision(pol, dict(A, severity="medium"))
    check("…medium waits, saying why", ok is False and "below security.auto_fix" in why, why)
    ok, why = sp.auto_fix_decision(pol, dict(A, precondition=sp.DEPENDENCY))
    check("…a finding no attacker reaches alone waits (SEC-ONODE-15-1)", ok is False and "attacker" in why, why)
    ok, why = sp.auto_fix_decision(pol, dict(A, documented_by=["ONODE-29 E12"]))
    check("…a finding that says the DESIGN is the hole waits (SEC-ONODE-16-2)", ok is False and "ONODE-29 E12" in why, why)
    check("…off is off", sp.auto_fix_decision({"auto_fix": False}, A)[0] is False)
    PROJECT["security"] = {"red_team": "always"}
    try:
        sp.red_team_policy("X-1")
        check("an unknown mode is loud", False)
    except ValueError:
        check("an unknown mode is loud", True)
    PROJECT["security"] = {"red_team": "per-card"}
    os.environ["ARES_PER_CARD"] = "0"
    check("ARES_PER_CARD=0 on this machine → nightly only", sp.red_team_policy("X-1")["mode"] == "nightly")
    os.environ.pop("ARES_PER_CARD")

    print("\n== 2. tests.passed → Ares in its own process → one event per NEW finding ==")
    FINDINGS[:] = [{"id": "SEC-X-1-1", "issue_key": "X-1", "status": "closed"}]
    CALLS = []

    ROUNDS = []
    orig["rounds"] = sp.rounds
    sp.rounds = lambda: list(ROUNDS)

    def fake_run(script, arg, cap, log, **_):
        CALLS.append((script, arg, cap))
        if script == "run_ares.py":
            FINDINGS.append({"id": "SEC-X-1-2", "issue_key": "X-1", "severity": "high", "status": "open"})
            ROUNDS.append({"issue_key": "X-1", "outcome": sp.FINISHED, "probes": 30, "steps": 34,
                           "findings": ["SEC-X-1-2"]})
        if script == "run_aegis.py":
            for f in FINDINGS:
                if f["id"] == arg:
                    f["fix_card"] = "X-9"
        return 0
    ch.run_agent_process = fake_run
    out = ch.on_tests_passed_ares(ev("tests.passed", {"issue_key": "X-1"}))
    check("Ares ran as run_ares.py <KEY> with its own token cap",
          CALLS and CALLS[0] == ("run_ares.py", "X-1", ch.ARES_RUN_TOKEN_CAP), CALLS)
    check("only the NEW finding becomes security.finding",
          [(e["type"], e["payload"]["finding_id"]) for e in out] == [("security.finding", "SEC-X-1-2")], out)
    PROJECT["security"] = {"red_team": "nightly"}
    CALLS.clear()
    check("nightly-only project → no per-card attack, no process",
          ch.on_tests_passed_ares(ev("tests.passed", {"issue_key": "X-1"})) == [] and not CALLS)

    print("\n== 3. security.finding → Aegis → fix card; design only where auto_fix ==")
    import core.tools.jira_ops as _jo3
    _c3 = getattr(_jo3, "add_issue_comment", None)
    NOTES3 = []
    _jo3.add_issue_comment = lambda key, body: NOTES3.append((key, body))
    PROJECT["security"] = {"red_team": "per-card"}
    out = ch.on_security_finding(ev("security.finding", {"issue_key": "X-1", "finding_id": "SEC-X-1-2"}))
    check("Aegis ran on the finding id", ("run_aegis.py", "SEC-X-1-2", ch.AEGIS_RUN_TOKEN_CAP) in CALLS, CALLS)
    check("auto_fix off (default) → the fix card waits for a person", out == [], out)
    PROJECT["security"] = {"red_team": "per-card", "auto_fix": True}
    out = ch.on_security_finding(ev("security.finding", {"issue_key": "X-1", "finding_id": "SEC-X-1-2"}))
    check("auto_fix on → design.requested for the FIX card",
          [(e["type"], e["payload"]["issue_key"]) for e in out] == [("design.requested", "X-9")], out)
    PROJECT["security"] = {"red_team": "per-card", "auto_fix": "critical"}
    NOTES3.clear()
    out = ch.on_security_finding(ev("security.finding", {"issue_key": "X-1", "finding_id": "SEC-X-1-2"}))
    check("auto_fix 'critical' + a HIGH finding → the card waits, and the card says why",
          out == [] and NOTES3 and NOTES3[-1][0] == "X-9" and "below security.auto_fix" in NOTES3[-1][1], (out, NOTES3))
    _jo3.add_issue_comment = _c3
    check("both handlers are in CHOREOGRAPHY",
          ch.on_tests_passed_ares in ch.CHOREOGRAPHY["tests.passed"]
          and ch.on_security_finding in ch.CHOREOGRAPHY["security.finding"])

    print("\n== 3b. a fix card that passed QA has its finding replayed and closed only on CLOSED ==")
    import core.tools.jira_ops as jo
    _o3b = (sp.replay, sp.Session, sp.update_finding, getattr(jo, "add_issue_comment", None))
    COMMENTS, UPD3 = [], []
    import agents.themis.agent as _th3b
    MOVES = []
    _real_advance, _real_qa_merge = _th3b.advance_card, ch._merge_artemis_qa_pr
    _th3b.advance_card = lambda key, state: MOVES.append((key, state))
    ch._merge_artemis_qa_pr = lambda key: None
    jo.add_issue_comment = lambda key, body: COMMENTS.append((key, body))
    sp.update_finding = lambda fid, **kw: UPD3.append((fid, kw))
    sp.Session = lambda key: object()
    try:
        FINDINGS[:] = [{"id": "SEC-X-1-5", "issue_key": "X-1", "status": "fixing", "fix_card": "X-9", "steps": [{"x": 1}]},
                       {"id": "SEC-X-1-6", "issue_key": "X-1", "status": "closed", "fix_card": "X-9", "steps": [{"x": 1}]},
                       {"id": "SEC-X-1-7", "issue_key": "X-1", "status": "fixing", "fix_card": "X-8", "steps": [{"x": 1}]}]
        sp.replay = lambda steps, s: (sp.CLOSED, "1. GET /x → 200  ✗")
        out = ch.on_tests_passed_close_findings(ev("tests.passed", {"issue_key": "X-9"}))
        check("CLOSED replay → closed through Aegis's close_finding; only this card's open finding",
              out == [] and [u[0] for u in UPD3] == ["SEC-X-1-5"] and UPD3[0][1]["status"] == "closed"
              and COMMENTS and COMMENTS[0][0] == "X-9" and "closed" in COMMENTS[0][1], (UPD3, COMMENTS))
        UPD3.clear(), COMMENTS.clear()
        sp.replay = lambda steps, s: (sp.INCONCLUSIVE, "1. ✓ 2. ✗")
        ch.on_tests_passed_close_findings(ev("tests.passed", {"issue_key": "X-9"}))
        check("INCONCLUSIVE → NOT closed; the fix card hears it with the transcript and the setup hint",
              UPD3 == [] and COMMENTS and "NOT CLOSED" in COMMENTS[0][1] and "setup" in COMMENTS[0][1] and "1. ✓ 2. ✗" in COMMENTS[0][1], COMMENTS)
        UPD3.clear(), COMMENTS.clear()
        check("a card with no finding of its own = nothing happens",
              ch.on_tests_passed_close_findings(ev("tests.passed", {"issue_key": "X-1"})) == [] and not UPD3 and not COMMENTS)
        check("it runs on tests.passed", ch.on_tests_passed_close_findings in ch.CHOREOGRAPHY["tests.passed"])

        print("\n== 3c. a fix card is DONE when its finding's replay is closed — and an OPEN replay goes back to the designer ==")
        # ONODE-68 (17 Nov 2026), the fix card of SEC-ONODE-66-1: design, 10 QA rows, code, gate 3,
        # 385/385 and the card moved to Done in nine minutes — with the replay exactly as OPEN as
        # before. The hole was a malformed Content-Length header; the contract was about unmatched routes.
        check("the CLOSED replay above is what moved the fix card to Done", MOVES == [("X-9", "done")], MOVES)
        MOVES.clear()
        ch.on_tests_passed_done(ev("tests.passed", {"issue_key": "X-9"}))
        check("QA green alone does NOT move a fix card whose finding is still open", MOVES == [], MOVES)
        ch.on_tests_passed_done(ev("tests.passed", {"issue_key": "X-1"}))
        check("…an ordinary card moves on QA green as it always did", MOVES == [("X-1", "done")], MOVES)
        MOVES.clear(), UPD3.clear(), COMMENTS.clear()
        ch._FIX_REPLAY_REVISIONS.clear()
        FINDINGS[0].update(title="Malformed Content-Length header leaks the framework body", impact="rejected by the HTTP parser before routing",
                           steps=[{"request": {"method": "GET", "path": "/nope", "headers": {"content-length": "abc"}},
                                   "expect": {"status": 400}, "evidence": True}])
        sp.replay = lambda steps, s: (sp.OPEN, "1. GET /nope [content-length: •••] → 400  ✓ [evidence: still shows the hole]")
        out = ch.on_tests_passed_close_findings(ev("tests.passed", {"issue_key": "X-9"}))
        check("an OPEN replay after the fix shipped → ONE design.requested for the fix card, the replay as its gap",
              [(e["type"], e["payload"]["issue_key"]) for e in out] == [("design.requested", "X-9")]
              and "STILL OPEN" in out[0]["payload"]["gaps"][0] and "GET /nope" in out[0]["payload"]["gaps"][0]
              and "content-length" in out[0]["payload"]["gaps"][0]
              and "rejected by the HTTP parser" in out[0]["payload"]["gaps"][0], out)
        check("…the finding is not closed, the card is not moved, and the card is told", UPD3 == [] and MOVES == [] and COMMENTS, (UPD3, MOVES))
        out = ch.on_tests_passed_close_findings(ev("tests.passed", {"issue_key": "X-9"}))
        check("…still OPEN after that redesign → no second loop: a person decides", out == [], out)

        f66 = {"id": "SEC-ZZ-66-1", "steps": [
            {"request": {"method": "GET", "path": "/nope?debug=1", "headers": {"content-length": "abc", "X-Request-Id": "r1"}},
             "expect": {"status": 400}, "evidence": True},
            {"request": {"method": "POST", "path": "/passes", "headers": {"x-seed": "1"}}, "expect": {"status": 201}, "setup": True}]}
        check("what an evidence request sends beyond an ordinary one: its header and query names (setup steps and the probe's own headers aside)",
              sp.evidence_inputs(f66) == [{"n": 1, "request": "GET /nope", "headers": ["content-length"], "query": ["debug"]}],
              sp.evidence_inputs(f66))
        narrated = {"ticket": "X-9", "business_rules": ["every unmatched route answers 404 {detail: Not Found}"],
                    "error_contract": [{"condition": "no route matches", "status": 404, "body": {"detail": "Not Found"}}],
                    "notes": ["The card's evidence (content-length: abc, ?debug=1) is narration of the old behaviour."]}
        probs = sp.fix_coverage_problems(f66, narrated)
        check("a contract that only NARRATES the replay's request in notes does not address the finding — both inputs named",
              len(probs) == 2 and "header `content-length`" in probs[0] and "query parameter `debug`" in probs[1]
              and "`notes` line does not count" in probs[0], probs)
        aimed = dict(narrated, error_contract=narrated["error_contract"] + [
            {"condition": "a request whose Content-Length header is not a number, with or without ?debug", "status": 400,
             "body": {"detail": "Bad Request"}}])
        check("…naming them in an obligation (an error's condition) answers it", sp.fix_coverage_problems(f66, aimed) == [])
        check("a finding whose requests send nothing special asks nothing of the contract",
              sp.fix_coverage_problems({"id": "S", "steps": [{"request": {"method": "GET", "path": "/x"}, "evidence": True}]}, narrated) == [])
        FINDINGS[0].update(steps=f66["steps"], status="fixing")
        import agents.prometheus.agent as _pa3c
        check("the designer's save runs it for a fix card (registered, under the project's policy)",
              len(_pa3c._check_fix_covers_replay(narrated)) == 2 and _pa3c._check_fix_covers_replay(aimed) == []
              and _pa3c._check_fix_covers_replay(dict(narrated, ticket="X-1")) == []
              and '_policy_gate("contract.fix_covers_replay"' in open(_pa3c.__file__, encoding="utf-8").read())
        check("…and a fix card's design task carries the replay's requests, not only the card's own words",
              "replay_brief(_f)" in open(ch.__file__, encoding="utf-8").read() and "GET /nope" in sp.replay_brief(f66))
    finally:
        _th3b.advance_card, ch._merge_artemis_qa_pr = _real_advance, _real_qa_merge
        sp.replay, sp.Session, sp.update_finding = _o3b[0], _o3b[1], _o3b[2]
        if _o3b[3] is not None:
            jo.add_issue_comment = _o3b[3]

    print("\n== 4. nightly regression: a closed hole that opens again is reopened ==")
    import tools.security_nightly as sn
    FINDINGS[:] = [{"id": "SEC-A", "issue_key": "X-1", "status": "closed", "steps": []},
                   {"id": "SEC-B", "issue_key": "X-1", "status": "closed", "steps": []},
                   {"id": "SEC-C", "issue_key": "X-1", "status": "open", "steps": []},
                   {"id": "SEC-D", "issue_key": "Y-1", "status": "closed", "steps": []}]
    UPDATES = []
    sp.update_finding = lambda fid, **kw: UPDATES.append((fid, kw))

    class FakeSession:
        def __init__(self, key):
            if key == "Y-1":
                raise sp.Refused("stack down")
    VERDICT = {"SEC-A": sp.OPEN, "SEC-B": sp.CLOSED}
    fake_sp = type("S", (), {})()
    for k in ("load_findings", "update_finding", "OPEN", "CLOSED", "INCONCLUSIVE", "red_team_policy"):
        setattr(fake_sp, k, getattr(sp, k))
    fake_sp.Session = FakeSession
    # replays happen in file order for the reachable closed findings: SEC-A, then SEC-B
    order = iter(["SEC-A", "SEC-B"])
    fake_sp.replay = lambda steps, s: (VERDICT[next(order)], "")
    rep = sn.regression(fake_sp)
    check("only CLOSED findings are replayed (open ones are Aegis's business)", rep["replayed"] == 2, rep)
    check("OPEN again → reopened, with a dated note",
          rep["reopened"] == ["SEC-A"] and UPDATES and UPDATES[0][0] == "SEC-A"
          and UPDATES[0][1]["status"] == "open" and "nightly" in UPDATES[0][1]["note"], (rep, UPDATES))
    check("a stack that cannot be reached is skipped, never reopened", len(rep["skipped"]) == 1, rep)

    print("\n== 5. nightly sweep: one Ares round per opted-in project, Aegis on each new finding ==")
    import core.contract_store as cs
    orig_pp, orig_newest = cs.project_prefixes, sn._newest_card
    cs.project_prefixes = lambda: ["ONODE", "SOB2", ""]
    sn._newest_card = lambda prefix: {"ONODE": "ONODE-12", "SOB2": "SOB2-12"}.get(prefix)
    POL = {"ONODE-12": "per-card", "SOB2-12": "off"}
    fake_sp.red_team_policy = lambda key: {"mode": POL[key], "auto_fix": False}
    FINDINGS[:] = []
    RUNS = []

    def sweep_run(script, arg, cap, log, **_):
        RUNS.append((script, arg.split(":")[0] if script == "run_ares.py" else arg))
        if script == "run_ares.py":
            FINDINGS.append({"id": "SEC-ONODE-12-1", "issue_key": "ONODE-12"})
            ROUNDS.append({"issue_key": "ONODE-12", "outcome": sp.OUT_OF_STEPS, "probes": 60, "steps": 60,
                           "findings": ["SEC-ONODE-12-1"]})
        return 0
    try:
        rep = sn.sweep(fake_sp, sweep_run, reachable=lambda card: True)
        check("ONODE swept, SOB2 (off) not, the default repo '' not",
              [r for r in RUNS if r[0] == "run_ares.py"] == [("run_ares.py", "Nightly sweep of ONODE")]
              and rep["projects"]["SOB2"] == "red team off", (RUNS, rep))
        check("the new finding went to Aegis", ("run_aegis.py", "SEC-ONODE-12-1") in RUNS, RUNS)
        RUNS.clear()
        rep = sn.sweep(fake_sp, sweep_run, reachable=lambda card: False)
        check("a target that does not answer → no Ares round, no tokens",
              not RUNS and "does not answer" in rep["projects"]["ONODE"], (RUNS, rep))
    finally:
        cs.project_prefixes, sn._newest_card = orig_pp, orig_newest

    print("\n== 6. the daemon starts the nightly once a day, after its hour ==")
    import run_kb_sync as kb
    tmp = tempfile.mkdtemp()
    kb._NIGHTLY_MARK = os.path.join(tmp, "nightly_last.txt")
    started = []
    early = datetime(2026, 11, 5, kb.SECURITY_NIGHTLY_HOUR - 1 if kb.SECURITY_NIGHTLY_HOUR > 0 else 0, 0)
    late = datetime(2026, 11, 5, max(kb.SECURITY_NIGHTLY_HOUR, 0) + 1, 0)
    if kb.SECURITY_NIGHTLY_HOUR > 0:
        check("before the hour → not started",
              kb.maybe_start_security_nightly(early, lambda: started.append(1)) is False and not started)
    check("after the hour → started", kb.maybe_start_security_nightly(late, lambda: started.append(1)) and started == [1])
    check("the same day again → not restarted (even if it crashed)",
          kb.maybe_start_security_nightly(late, lambda: started.append(1)) is False and started == [1])
    check("the next day → started again",
          kb.maybe_start_security_nightly(datetime(2026, 11, 6, late.hour), lambda: started.append(1))
          and started == [1, 1])
finally:
    roles.declared_project = orig["declared"]
    sp.targets_for, sp.load_findings, sp.update_finding = orig["targets"], orig["load"], orig["update"]
    ch.run_agent_process = orig["run"]
    if "rounds" in orig:
        sp.rounds = orig["rounds"]

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
