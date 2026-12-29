# -*- coding: utf-8 -*-
"""Gate 2's advisor is heard by the test designer, and every note is scored (18 Nov 2026).

ONODE-66 (16 Nov): the advisor said TC-006 expected the catch-all's body on a route that keeps its own
404. The note stayed in a log; a whole QA round found the same thing. The user: a note must be right —
and when it is not, fix the advisor there. So a note that names a row goes to the designer, and what
became of that row is kept.

What must hold, no LLM, no network:
  1. only notes that name a row of the reviewed CSV travel; review_tests hands them on
  2. the chain: an approved CSV with row notes → ONE advisor round for Athena (policy-aware);
     after it, gate 2 again and on to testcsv.approved; an unfinished answer never holds the card
  3. Athena may finish "ADVISOR NOTES CHECKED" with no PR only when she answers every questioned row
  4. the record: each note with its row's fingerprint; settled as changed / kept / gone; a report
     that lists every KEPT note (the ones to read: a wrong note, or a defended wrong row)

Run: python evals/test_advisor_notes.py
"""
import csv
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["LESSONS_DIR"] = tempfile.mkdtemp(prefix="advisor_eval_lessons_")
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="advisor_eval_chain_")
os.environ.pop("OLYMPUS_POLICY_REVIEW_ROWS_AGREE_WITH_CONTRACT", None)

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Themis"
import core.advisor_notes as an  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:700])


ROWS = [{"CaseID": "TC-001", "Covers": "E1", "Steps": "GET /nope", "ExpectedResult": "HTTP 404 {'detail': 'Not Found'}"},
        {"CaseID": "TC-006", "Covers": "B5", "Steps": "GET /passes/999999999",
         "ExpectedResult": "HTTP 404 {'detail': 'Not Found'}"}]
NOTE = ("TC-006 (Covers B5): the row expects {'detail': 'Not Found'} for GET /passes/999999999; the contract's "
        "B5 says a route-owned 404 keeps {'detail': 'pass not found'}")

print("== 1. which notes travel ==")
got = an.row_notes([NOTE, "GET /passes/abc/extra has no test case", "TC-099 (Covers B1): not a row of this file"], ROWS)
check("a note naming a row of THIS csv travels; a coverage remark and a note on an unknown row do not",
      got == [" ".join(NOTE.split())], got)

import agents.themis.agent as th  # noqa: E402

_o = (th.get_design_contract, th._fetch_test_cases, th._validate_saved_csv, th._validate_amend_scope, th._judge)
try:
    th.get_design_contract = lambda key: {"ticket": key, "error_contract": [{"condition": "no route", "status": 404,
                                                                              "body": {"detail": "Not Found"}}],
                                          "business_rules": ["a route-owned 404 keeps its own body"]}
    th._fetch_test_cases = lambda key: [{"id": "TC-001", "title": "x"}, {"id": "TC-006", "title": "y"}]
    th._validate_saved_csv = lambda key, c=None: ([], ROWS)
    th._validate_amend_scope = lambda key, c: []
    th._judge = lambda skill, ctx: {"verdict": "REJECT", "gaps": [NOTE, "coverage remark"], "summary": "x"}
    r = th.review_tests("ZZA-66")
    check("review_tests still APPROVES (the advisor never blocks) and hands on the row notes",
          r["approved"] and r.get("row_notes") == [" ".join(NOTE.split())], r)
    th._judge = lambda skill, ctx: {"verdict": "APPROVE", "gaps": [], "summary": "ok"}
    check("…no note, no row_notes", not th.review_tests("ZZA-66").get("row_notes"))
finally:
    th.get_design_contract, th._fetch_test_cases, th._validate_saved_csv, th._validate_amend_scope, th._judge = _o

print("\n== 2. the chain ==")
import a2a.choreography as ch  # noqa: E402
import tools.sync_test_pipeline as stp  # noqa: E402
import core.tools.apollo_client as apc  # noqa: E402

tmp = tempfile.mkdtemp(prefix="advisor_eval_csv_")
CSV = os.path.join(tmp, "ZZA-66.csv")


def write_csv(rows):
    with open(CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["CaseID", "Covers", "Steps", "ExpectedResult"])
        w.writeheader()
        w.writerows(rows)


write_csv(ROWS)
REVIEW = {"r": {"approved": True, "row_notes": [NOTE]}}
_oc = (stp.sync_test_pipeline, th.review_tests, apc.get_design_contract, ch._athena_csv)
stp.sync_test_pipeline = lambda key, path: {"success": True, "message": "stub"}
th.review_tests = lambda key: dict(REVIEW["r"])
apc.get_design_contract = lambda key: {}
ch._athena_csv = lambda key: CSV


def ev(t, payload):
    return {"type": t, "payload": payload}


try:
    ch._ADVISOR_ROUNDS.clear()
    out = ch.on_testcsv_ready_review(ev("testcsv.ready", {"issue_key": "ZZC-66"}))
    check("approved + row notes → ONE advisor round for the test designer (design.approved, advisor=True)",
          [e["type"] for e in out] == ["design.approved"] and out[0]["payload"].get("advisor") is True
          and out[0]["payload"]["gaps"] == [NOTE], out)
    out = ch.on_testcsv_ready_review(ev("testcsv.ready", {"issue_key": "ZZC-66"}))
    check("…gate 2 again after her answer: the notes are not sent twice — testcsv.approved",
          [e["type"] for e in out] == ["testcsv.approved"], out)
    ch._ADVISOR_ROUNDS.clear()
    os.environ["OLYMPUS_POLICY_REVIEW_ROWS_AGREE_WITH_CONTRACT"] = "advisory"
    out = ch.on_testcsv_ready_review(ev("testcsv.ready", {"issue_key": "ZZB-1"}))
    check("a project that sets the gate advisory keeps the notes in the log only", [e["type"] for e in out] == ["testcsv.approved"], out)
    os.environ.pop("OLYMPUS_POLICY_REVIEW_ROWS_AGREE_WITH_CONTRACT", None)
    REVIEW["r"] = {"approved": True}
    out = ch.on_testcsv_ready_review(ev("testcsv.ready", {"issue_key": "ZZB-2"}))
    check("no notes → straight on, as before", [e["type"] for e in out] == ["testcsv.approved"], out)

    TASKS = []
    RESULT = {"r": "ℹ️ ADVISOR NOTES CHECKED — TC-006 stands: B5 …"}
    _or = (ch._run_resuming, ch._no_qa_work)
    ch._run_resuming = lambda fn, task, agent, key: TASKS.append(task) or RESULT["r"]
    ch._no_qa_work = lambda key: False
    try:
        out = ch.on_design_approved_athena(ev("design.approved", {"issue_key": "ZZA-66", "advisor": True, "gaps": [NOTE]}))
        check("her task says the design PASSED gate 2 and names the questioned row — not 'REJECTED'",
              an.MARK in TASKS[-1] and "PASSED gate 2" in TASKS[-1] and "TC-006" in TASKS[-1]
              and "REJECTED the test design" not in TASKS[-1], TASKS[-1][-600:])
        check("…her finished answer goes back to gate 2", [e["type"] for e in out] == ["testcsv.ready"], out)
        RESULT["r"] = None
        out = ch.on_design_approved_athena(ev("design.approved", {"issue_key": "ZZA-66", "advisor": True, "gaps": [NOTE]}))
        check("an advisor round that did not finish never holds the card — gate 2 judges the file as it is",
              [e["type"] for e in out] == ["testcsv.ready"], out)
        out = ch.on_design_approved_athena(ev("design.approved", {"issue_key": "ZZA-66", "gaps": ["a real rejection"]}))
        check("…while an unfinished round after a REAL rejection still stops, as before", out == [], out)
    finally:
        ch._run_resuming, ch._no_qa_work = _or
finally:
    stp.sync_test_pipeline, th.review_tests, apc.get_design_contract, ch._athena_csv = _oc

print("\n== 3. her honest finish ==")
task = "Design test cases for ZZA-66." + an.task_text([NOTE, "TC-001 (Covers E1): another question"])
ok, why = an.checked_exit(task, "ADVISOR NOTES CHECKED: TC-006 stands — B5 says the route keeps its body")
check("an answer that leaves a questioned row out is refused, naming it", not ok and "TC-001" in why, why)
ok, why = an.checked_exit(task, "advisor notes checked: TC-006 per B5 …; TC-001 per E1 …")
check("…answering every questioned row is accepted (no save, no PR)", ok and not why, why)
ok, why = an.checked_exit(task, "ADVISOR NOTES CHECKED: TC-006 — the note was right and the row was corrected; "
                               "TC-001 — BLOCKED on saving it, the validator refuses the right row")
check("OLY-55: an answer that admits a note is right (or a blocked save) is not 'the rows stand'",
      not ok and "save_test_design" in why, why)
check("…and outside an advisor round the words mean nothing", an.checked_exit("Design test cases for ZZA-66.",
                                                                               "ADVISOR NOTES CHECKED: TC-006") == (False, ""))
src = open(os.path.join(ROOT, "agents", "athena", "agent.py"), encoding="utf-8").read()
check("Athena's task_complete reads it before the 'no PR yet' refusal",
      "_adv_exit(_task0, _sum)" in src and src.index("_adv_exit(_task0, _sum)") < src.index("You have NOT created a Pull Request yet"))

print("\n== 4. the record ==")
write_csv(ROWS)
check("each note is kept with the fingerprint of its row", an.record("ZZA-66", [NOTE], CSV) == 1)
write_csv([ROWS[0], dict(ROWS[1], ExpectedResult="HTTP 404 {'detail': 'pass not found'}")])
check("the row changed after the note → settled as TAKEN", an.settle("ZZA-66", CSV) == [("TC-006", "changed")])
check("…settled once", an.settle("ZZA-66", CSV) == [])
an.record("ZZA-67", ["TC-001 (Covers E1): the row expects X; E1 says Y"], CSV)
check("a row left as it was → KEPT", an.settle("ZZA-67", CSV) == [("TC-001", "kept")])
rep = an.report("ZZA")
check("the report counts taken vs kept and lists every KEPT note to read",
      "2 note(s)" in rep and "1 taken" in rep and "1 kept" in rep and "ZZA-67 TC-001" in rep
      and "30-test-review.md" in rep, rep)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
