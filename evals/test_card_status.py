# -*- coding: utf-8 -*-
"""The board follows the chain: Themis moves the card as the verdicts land, and the KB's copy of
the status is refreshed at once (5 Nov 2026).

What was found: ONODE-12/14/16/17 — merged, deployed, QA green since 2-5 Nov — all still read
"To Do" on Jira. No handler had ever moved a card; `sync_ticket_status` faithfully copied the
stale board into the KB every 30 minutes, so Apollo answered "what is done?" from a board on which
nothing was.

  1. transition_issue: by status NAME, first reachable candidate, unchanged when already there,
     an honest error when the workflow offers no path (no silent "0")
  2. advance_card: moves + refreshes the KB; a Jira failure is logged, never raised
  3. the chain: gate 1 PASS → In Progress · a PR at gate 3 → In Review · tests.passed → Done;
     tests.passed is owned by Themis before the red team runs

No network, no Jira, no DB. Run: python evals/test_card_status.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Themis"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.tools.jira_ops as jo  # noqa: E402

# ── a fake Jira: a card + its Design Contract subtask, the ONODE workflow ──────────────────────
import re  # noqa: E402

BOARD = {"status": "To Do", "sub": "To Do", "posted": []}       # status = ONODE-9, sub = ONODE-3
WORKFLOW = [("11", "To Do"), ("21", "In Progress"), ("31", "In Review"), ("41", "Done")]


def _slot(url):
    m = re.search(r"/issue/(ONODE-\d+)", url)
    return "sub" if m and m.group(1) == "ONODE-3" else "status"


def fake_api(method, url, payload=None):
    if method == "GET" and "search/jql" in url:
        return 200, {"issues": [{"key": "ONODE-3", "fields": {"summary": "Design Contract: quote"}}]
                     if "ONODE-9" in url else []}
    if method == "GET" and url.endswith("?fields=status"):
        return 200, {"fields": {"status": {"name": BOARD[_slot(url)]}}}
    if method == "GET" and url.endswith("/transitions"):
        return 200, {"transitions": [{"id": i, "name": n, "to": {"name": n}} for i, n in WORKFLOW]}
    if method == "POST" and url.endswith("/transitions"):
        tid = payload["transition"]["id"]
        BOARD[_slot(url)] = dict(WORKFLOW)[tid]
        BOARD["posted"].append(tid)
        return 204, {}
    return 500, "unexpected " + url


orig_api = jo._jira_api
jo._jira_api = fake_api
try:
    print("== 1. transition_issue ==")
    r = jo.transition_issue("onode-9", "In Progress")
    check("moves by status name, case-insensitive key", r == {"success": True, "from": "To Do", "to": "In Progress"}, r)
    r = jo.transition_issue("ONODE-9", "in progress")
    check("already there = success + unchanged, nothing posted",
          r.get("unchanged") and len(BOARD["posted"]) == 1, (r, BOARD))
    r = jo.transition_issue("ONODE-9", ["Won't Do", "Cancelled", "Done"])
    check("candidates: the first the workflow offers (no Won't Do here → Done)",
          r["success"] and r["to"] == "Done" and BOARD["status"] == "Done", r)
    WORKFLOW_ALL = WORKFLOW
    WORKFLOW = [("41", "Done")]
    r = jo.transition_issue("ONODE-9", "Archived")
    check("no path = an honest error naming what the workflow offers",
          not r["success"] and "no transition" in r["error"] and "Done" in r["error"], r)
    WORKFLOW = WORKFLOW_ALL
    check("a missing key is refused", not jo.transition_issue("", "Done")["success"])

    # ONODE-68 (17 Nov 2026): the finding closed on a real replay and the move to Done was reset on
    # the wire (the network layer retries reads, never a write). A transition can be CHECKED first.
    BOARD.update(status="In Review", posted=[])
    DROP = {"posts": 1, "applied": False}

    def flaky_api(method, url, payload=None):
        if method == "POST" and url.endswith("/transitions") and DROP["posts"] > 0:
            DROP["posts"] -= 1
            if DROP["applied"]:                      # the server did it; only the answer was lost
                fake_api(method, url, payload)
            return -1, "('Connection aborted.', ConnectionResetError(10054, 'forcibly closed'))"
        return fake_api(method, url, payload)
    jo._jira_api = flaky_api
    r = jo.transition_issue("ONODE-9", "Done")
    check("a transition whose POST got no answer is checked and asked again — the card moves",
          r == {"success": True, "from": "In Review", "to": "Done"} and BOARD["status"] == "Done"
          and BOARD["posted"] == ["41"], (r, BOARD))
    BOARD.update(status="In Review", posted=[])
    DROP.update(posts=1, applied=True)
    r = jo.transition_issue("ONODE-9", "Done")
    check("…and when the server HAD applied it, it is not sent a second time (the status is read first)",
          r["success"] and r["to"] == "Done" and BOARD["posted"] == ["41"], (r, BOARD))
    BOARD.update(status="In Review", posted=[])
    DROP.update(posts=99, applied=False)
    r = jo.transition_issue("ONODE-9", "Done")
    check("a Jira that never answers is still an honest failure, after the bounded retries",
          not r["success"] and "(-1)" in r["error"] and DROP["posts"] == 99 - 1 - jo.TRANSITION_RETRIES, (r, DROP))
    jo._jira_api = fake_api
    BOARD.update(status="Done", posted=["41"])

    print("\n== 2. advance_card ==")
    import agents.themis.agent as th  # noqa: E402
    import tools.sync_ticket_status as sts  # noqa: E402
    refreshed = []
    orig_refresh = sts.refresh_one
    sts.refresh_one = lambda key: refreshed.append(key) or "ok"
    try:
        BOARD["status"] = "To Do"
        r = th.advance_card("ONODE-9", "building")
        check("gate 1 → In Progress, and the KB's copy refreshed", BOARD["status"] == "In Progress"
              and refreshed[0] == "ONODE-9", (r, BOARD, refreshed))
        check("...and the Design Contract subtask (Prometheus's deliverable) is Done, refreshed too",
              BOARD["sub"] == "Done" and refreshed == ["ONODE-9", "ONODE-3"], (BOARD, refreshed))
        r = th.advance_card("ONODE-9", "building")
        check("already there: nothing refreshed twice", r.get("unchanged") and refreshed == ["ONODE-9", "ONODE-3"], r)
        jo._jira_api = lambda *a, **k: (-1, "connection refused")
        r = th.advance_card("ONODE-9", "done")
        check("a Jira failure is reported, not raised, and the gate goes on",
              r["success"] is False and "connection refused" in r["error"], r)
        jo._jira_api = fake_api
    finally:
        sts.refresh_one = orig_refresh

    print("\n== 3. the chain moves the card ==")
    import a2a.choreography as ch  # noqa: E402
    moves = []
    orig_adv = th.advance_card
    th.advance_card = lambda key, stage: moves.append((key, stage)) or {"success": True}
    orig_review = th.review_design
    th.review_design = lambda key: {"approved": True}
    try:
        ev = {"payload": {"issue_key": "ONODE-9"}}
        out = ch.on_design_ready_review(ev)
        check("gate 1 PASS → In Progress, then design.approved",
              moves == [("ONODE-9", "building")] and out and out[0]["type"] == "design.approved", (moves, out))
        th.review_design = lambda key: {"approved": False, "gaps": ["x"]}
        moves.clear()
        ch.on_design_ready_review(ev)
        check("gate 1 REJECT moves nothing", moves == [], moves)
        out = ch.on_tests_passed_done(ev)
        check("tests.passed → Done, no further event", moves == [("ONODE-9", "done")] and out == [], (moves, out))
        check("tests.passed is Themis's first, the red team's after",
              ch.CHOREOGRAPHY["tests.passed"][:2] == [ch.on_tests_passed_done, ch.on_tests_passed_ares])
        import inspect
        src = inspect.getsource(ch.on_code_ready_review)
        check("gate 3 marks the card In Review once a diff exists, before the verdict",
              'advance_card(key, "review")' in src and src.index("return []") < src.index('advance_card(key, "review")')
              < src.index("review_code("), None)
        from core.roles import load_role
        check("the role says so: Themis listens tests.passed → on_tests_passed_done",
              load_role("Themis").listens.get("tests.passed") == "on_tests_passed_done")

        print("\n== 3b. tests.passed also merges Artemis's QA PR — only when every new baseline passed review ==")
        import subprocess as _sp
        GIT, GH = {}, []
        orig_git, orig_run = ch.run_git_cmd, _sp.run
        orig_review, orig_mode = ch._review_added_baselines, type(ch.settings).gate3_mode_for

        class _Done:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        def fake_git(cmd, cwd=None, **kw):
            if "rev-parse --abbrev-ref HEAD" in cmd:
                return GIT.get("branch", "feature/ONODE-9-Artemis-rf_x\n")
            if "diff --name-status" in cmd:
                return GIT.get("diff", "")
            return ""

        def fake_run(cmd, **kw):
            GH.append(cmd[:3])
            if cmd[:3] == ["gh", "pr", "view"]:
                return _Done(0, "OPEN")
            return _Done(0)
        ch.run_git_cmd, _sp.run = fake_git, fake_run
        type(ch.settings).gate3_mode_for = lambda self, key=None: "auto"
        import core.visual as _vis
        orig_bd = _vis.baseline_dirs
        _vis.baseline_dirs = lambda ws: ["baselines/node_demo"]
        try:
            GIT["diff"] = "A\ttests/node_demo/ONODE-9.spec.ts\nA\tbaselines/node_demo/ONODE-9-TC-003.png\n"
            ch._review_added_baselines = lambda key, ws, added: {"ok": True, "lines": [f"✅ {a}" for a in added]}
            GH.clear()
            check("new baselines, review clean, mode auto → merged (comment, label, merge)",
                  ch._merge_artemis_qa_pr("ONODE-9") is True and ["gh", "pr", "merge"] in GH and ["gh", "pr", "comment"] in GH, GH)
            ch._review_added_baselines = lambda key, ws, added: {"ok": False, "lines": ["⛔ TC-003: the picture shows ['ซื้อเลย'] which the row says the screen HIDES"]}
            GH.clear()
            check("a picture that failed review → not merged, the reasons commented",
                  ch._merge_artemis_qa_pr("ONODE-9") is False and ["gh", "pr", "merge"] not in GH and ["gh", "pr", "comment"] in GH, GH)
            GIT["diff"] = "A\ttests/node_demo/ONODE-9.spec.ts\nM\tbaselines/node_demo/ONODE-9-TC-003.png\n"
            ch._review_added_baselines = lambda key, ws, added: {"ok": True, "lines": []}
            GH.clear()
            check("a CHANGED baseline → not merged, a person decides (tools.visual_approve named)",
                  ch._merge_artemis_qa_pr("ONODE-9") is False and ["gh", "pr", "merge"] not in GH
                  and ["gh", "pr", "comment"] in GH, GH)
            GIT["diff"] = "A\ttests/node_demo/ONODE-9.spec.ts\n"
            GH.clear()
            check("no baseline at all (an API suite) → merged", ch._merge_artemis_qa_pr("ONODE-9") is True and ["gh", "pr", "merge"] in GH, GH)
            # ONODE-32 r11 (10 Nov 2026): nothing to publish → no PR → no "merge failed", no comment
            _fr = _sp.run
            _sp.run = lambda cmd, **kw: (GH.append(cmd[:3]) or _Done(1, "", 'no pull requests found for branch "x"'))                 if cmd[:3] == ["gh", "pr", "view"] else fake_run(cmd, **kw)
            GH.clear()
            check("a round that opened no PR → nothing to merge, no comment, no merge attempt",
                  ch._merge_artemis_qa_pr("ONODE-9") is False and ["gh", "pr", "merge"] not in GH
                  and ["gh", "pr", "comment"] not in GH, GH)
            _sp.run = _fr
            type(ch.settings).gate3_mode_for = lambda self, key=None: "advisory"
            GH.clear()
            check("mode advisory → never merges", ch._merge_artemis_qa_pr("ONODE-9") is False and GH == [], GH)
            type(ch.settings).gate3_mode_for = lambda self, key=None: "auto"
            GIT["branch"] = "main\n"
            check("on main → nothing to merge", ch._merge_artemis_qa_pr("ONODE-9") is False)
            GIT["branch"] = "feature/ONODE-9-Artemis-rf_x\n"
            merged = []
            orig_m = ch._merge_artemis_qa_pr
            ch._merge_artemis_qa_pr = lambda key: merged.append(key) or True
            moves.clear()
            ch.on_tests_passed_done({"payload": {"issue_key": "ONODE-9"}})
            check("on_tests_passed_done: card Done, then the QA PR merge is attempted", moves == [("ONODE-9", "done")] and merged == ["ONODE-9"])
            ch._merge_artemis_qa_pr = orig_m
            check("the role declares review.visual", "review.visual" in load_role("Themis").guardrails)

            print("\n== 3c. a deploy that fails after the merge tells the card (6 Nov 2026) ==")
            import agents.hermes.agent as hm
            import core.tools.jira_ops as _jo
            NOTES = []
            orig_deploy, orig_note = hm.run_hermes_deploy, getattr(_jo, "add_issue_comment", None)
            hm.run_hermes_deploy = lambda key: "❌ Deploy halted — smoke 0/1: the success body is missing ['idempotent']"
            _jo.add_issue_comment = lambda key, body: NOTES.append((key, body))
            try:
                out = ch.on_code_merged({"payload": {"issue_key": "ONODE-9"}})
                check("failed deploy → no deploy.done, the card gets Hermes's report",
                      out == [] and NOTES and NOTES[0][0] == "ONODE-9" and "Deploy to the QA environment FAILED" in NOTES[0][1]
                      and "missing ['idempotent']" in NOTES[0][1], (out, NOTES))
                NOTES.clear()
                hm.run_hermes_deploy = lambda key: "✅ Deployed and smoke-tested"
                out = ch.on_code_merged({"payload": {"issue_key": "ONODE-9"}})
                check("a green deploy → deploy.done, no comment", out and out[0]["type"] == "deploy.done" and NOTES == [], (out, NOTES))
            finally:
                hm.run_hermes_deploy = orig_deploy
                if orig_note is not None:
                    _jo.add_issue_comment = orig_note
        finally:
            ch.run_git_cmd, _sp.run = orig_git, orig_run
            ch._review_added_baselines, type(ch.settings).gate3_mode_for = orig_review, orig_mode
            _vis.baseline_dirs = orig_bd
    finally:
        th.advance_card, th.review_design = orig_adv, orig_review
finally:
    jo._jira_api = orig_api

print("\n== 4. check_board_drift: the board against what is on main ==")
import tools.check_board_drift as bd  # noqa: E402

ISSUES = {"ONODE-8": {"status": "Done", "parent": None, "summary": "[API] Buy a pass"},
          "ONODE-9": {"status": "Done", "parent": "ONODE-8", "summary": "Design Contract: buy"},
          "ONODE-12": {"status": "To Do", "parent": None, "summary": "Security fix"},
          "ONODE-13": {"status": "To Do", "parent": "ONODE-12", "summary": "Design Contract: harden"},
          "ONODE-14": {"status": "In Review", "parent": None, "summary": "[MOBILE] quote"},
          "ONODE-30": {"status": "Done", "parent": None, "summary": "closed by a person, no contract"}}
res = bd.scan(["ONODE", "EMPTY", "BROKEN"],
              board_fn=lambda p: ISSUES if p == "ONODE" else (_ for _ in ()).throw(RuntimeError("jira 503")),
              delivered_fn=lambda p: {"ONODE": {"ONODE-8", "ONODE-12", "ONODE-14", "ONODE-40"}, "EMPTY": set(),
                                      "BROKEN": {"BROKEN-1"}}[p])
drift = {(k, why.split(",")[0]) for k, _s, why in res["drift"]}
check("a delivered card not Done is drift; a Done one is not; Done-without-contract is not judged",
      ("ONODE-12", "contract on main") in drift and ("ONODE-14", "contract on main") in drift
      and not any(k in ("ONODE-8", "ONODE-30") for k, _ in drift), res["drift"])
check("the design subtask of a delivered card must be Done too", ("ONODE-13", "design subtask of delivered ONODE-12 not Done") in drift, res["drift"])
check("a contract on main with no card on the board is named", any(k == "ONODE-40" and "no such card" in why for k, _s, why in res["drift"]))
check("a project with nothing on main is skipped; a Jira failure is reported, not counted",
      res["checked"] == 4 and res["errors"] == [("BROKEN", "jira 503")], (res["checked"], res["errors"]))
out = bd.report(res)
check("the report names the fix and is not the clean phrase", "--fix" in out and bd.CLEAN_PHRASE not in out and "board 4 drift" in out, out)
check("clean = the exact phrase the daemon compares", bd.CLEAN_PHRASE in bd.report({"checked": 3, "drift": [], "errors": []}))
moved = []
import agents.themis.agent as th2  # noqa: E402
orig_adv2 = th2.advance_card
th2.advance_card = lambda key, stage: moved.append((key, stage)) or {"success": True}
try:
    check("--fix: Themis closes each drifted CARD; the subtask follows its parent inside advance_card",
          sorted(bd.fix(res)) == ["ONODE-12", "ONODE-14", "ONODE-40"] and all(s == "done" for _, s in moved)
          and ("ONODE-13", "done") not in moved, moved)
finally:
    th2.advance_card = orig_adv2

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
