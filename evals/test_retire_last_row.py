# -*- coding: utf-8 -*-
"""A test design may lose its LAST row when the contract asks QA for nothing (19 Dec 2026, OLY-47).

ONODE-80 bumped `glob` in the mobile app. Its contract puts every obligation at the unit layer
("no behaviour change … this card carries no acceptance obligation") and declares TC-001 — the one
delivered row, citing only B8 — in `modifies.cases`. Asked to retire it, Athena sent
{"CaseID": "TC-001", "retire": true} three times; the merge left an empty list and
"Test case list is empty" refused it every time. The row could leave by no means at all, and its
Maestro flow sat in an open QA PR (#352) for three weeks. Behind it two more walls stood: gate 2
asked for ">= 3" rows from a contract with no acceptance id and rejected a CSV with no data row,
and the KB sync returned an error on a header-only file instead of removing the retired TestCase.

Now: the save writes the header alone when every row is retired AND the contract (readable) has no
acceptance obligation; gate 2 asks such a contract for 0 rows; the sync removes the card's
TestCases. A card QA must prove still cannot be emptied.

No LLM, no git, no network.   Run: python evals/test_retire_last_row.py
"""
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Athena"
import agents.athena.agent as at  # noqa: E402
import core.agent_context as ac  # noqa: E402
import core.artifact_diff as ad  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:900])


KEY = "ZZR-1"
ROW = {"CaseID": "TC-001", "TestType": "Positive", "Description": "Verify the bump changes nothing",
       "PreRequisites": "Mock: None", "Steps": "Run the declared checks", "ExpectedResult": "they pass",
       "Post-Assertions": "None", "Teardown": "None", "Covers": "B1"}
# the shape ONODE-80's contract has: business rules all moved to unit by test_layers
NO_ACCEPTANCE = {"ticket": KEY, "business_rules": ["B1: no behaviour change"],
                 "test_layers": {"B1": "unit"}, "modifies": {"cases": ["TC-001"]}}
WITH_ACCEPTANCE = {"ticket": KEY, "business_rules": ["B1: a pass costs 500"],
                   "test_layers": {}, "modifies": {"cases": ["TC-001"]}}

OUT, WORK = tempfile.mkdtemp(prefix="retire_out_"), tempfile.mkdtemp(prefix="retire_ws_")


class FakeSettings:
    def __getattr__(self, name):
        if name == "TEST_DESIGN_DIR":
            return OUT
        if name == "AGENT_WORKSPACE":
            return WORK
        return getattr(settings, name)


import tools.sync_test_pipeline as stp  # noqa: E402

contract_now = {"c": NO_ACCEPTANCE}
synced = []
_orig = (ad.delivered_rows, at._load_contract, at._contract_for_file, at.settings, stp.sync_test_pipeline,
         at.git_commit, at.git_push, at.create_pr)
ad.delivered_rows = lambda ws, rel: ([dict(ROW)], True) if rel.endswith(f"{KEY}.csv") else ([], False)
at._load_contract = lambda key: contract_now["c"]
at._contract_for_file = lambda filename: contract_now["c"]
at.settings = FakeSettings()
stp.sync_test_pipeline = lambda issue_key, path: synced.append((issue_key, path)) or {"success": True}
at.git_commit = at.git_push = lambda *a, **k: "(git stubbed)"
at.create_pr = lambda *a, **k: "(pr stubbed)"
ac.set_issue_key(KEY)
try:
    print("\n== 1. the save: every row retired ==")
    merged, note = at._merge_partial_amendment(f"{KEY}.csv", [{"CaseID": "TC-001", "retire": True}])
    check("retiring the only delivered row merges to an empty list", merged == [] and "retired" in note, (merged, note))

    contract_now["c"] = WITH_ACCEPTANCE
    res = at.save_test_design(f"{KEY}.csv", [{"CaseID": "TC-001", "retire": True}])
    check("a contract with an acceptance id: the file may NOT be emptied — refused, naming the ids",
          res.startswith("❌") and "B1" in res and "acceptance" in res and not synced, res[:400])
    check("…and nothing was written", not os.path.exists(os.path.join(OUT, f"{KEY}.csv")))

    contract_now["c"] = None
    res = at.save_test_design(f"{KEY}.csv", [{"CaseID": "TC-001", "retire": True}])
    check("no readable contract: refused too (unknown is not 'no acceptance')", res.startswith("❌"), res[:300])

    contract_now["c"] = NO_ACCEPTANCE
    res = at.save_test_design(f"{KEY}.csv", [{"CaseID": "TC-001", "retire": True}])
    check("a contract with no acceptance obligation: the save goes through (ONODE-80 was refused 3x here)",
          res.lstrip().startswith("✅") and "(0 test cases)" in res, res[:400])
    with open(os.path.join(OUT, f"{KEY}.csv"), encoding="utf-8") as f:
        text = f.read()
    check("the file keeps its header and no row", text.strip() == ",".join(at.CSV_COLUMNS), text)
    check("…and the KB sync ran for it", synced and synced[-1][0] == KEY, synced)

    print("\n== 2. an empty list that retired nothing is still refused ==")
    res = at.save_test_design(f"{KEY}.csv", [])
    check("[] with no retire marker → 'Test case list is empty'", "empty" in res and res.startswith("❌"), res[:300])
finally:
    (ad.delivered_rows, at._load_contract, at._contract_for_file, at.settings, stp.sync_test_pipeline,
     at.git_commit, at.git_push, at.create_pr) = _orig

print("\n== 3. gate 2: a contract that decides no acceptance asks for no row ==")
settings.CURRENT_AGENT_NAME = "Themis"
import agents.themis.agent as th  # noqa: E402
check("test_layers set, nothing at acceptance → no acceptance layer", th._no_acceptance_layer(NO_ACCEPTANCE))
check("an acceptance obligation → it has one", not th._no_acceptance_layer(WITH_ACCEPTANCE))
check("a contract that never set its layers → the old floor stands",
      not th._no_acceptance_layer({"ticket": KEY, "worked_examples": ["1 → 2"]}))
check("no contract → the old floor stands", not th._no_acceptance_layer(None))
src = open(th.__file__, encoding="utf-8").read()
check("review_tests sets need = 0 for it, and an empty saved CSV is not a gap for it",
      "need = 0" in src and src.count("_no_acceptance_layer(contract)") >= 2)

print("\n== 4. the KB sync: a header-only file removes the card's TestCases ==")
import core.card_keys as ck  # noqa: E402
runs = []


class _Res:
    def consume(self):
        class C:
            class counters:
                nodes_deleted = 1
        return C()


class _Session:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        runs.append((q, kw))
        return _Res()


class _Driver:
    def session(self):
        return _Session()

    def close(self):
        pass


_o2 = (stp.get_neo4j_driver, ck.jira_status)
stp.get_neo4j_driver = lambda: _Driver()
ck.jira_status = lambda key: "open"
empty_csv = os.path.join(OUT, "header_only.csv")
with open(empty_csv, "w", encoding="utf-8") as f:
    f.write(",".join(at.CSV_COLUMNS) + "\n")
garbage = os.path.join(OUT, "garbage.csv")
with open(garbage, "w", encoding="utf-8") as f:
    f.write("not,a,design\n")
try:
    r = stp.sync_test_pipeline("ONODE-80", empty_csv)
    cleanup = [kw for q, kw in runs if "DETACH DELETE tc" in q]
    check("header only → success, and the cleanup ran with no valid case id (every TestCase leaves)",
          r.get("success") and cleanup and cleanup[0].get("valid_tc_ids") == [], (r, runs))
    runs.clear()
    r = stp.sync_test_pipeline("ONODE-80", garbage)
    check("a file that is no test design at all is still an error, and nothing is deleted",
          not r.get("success") and not runs, (r, runs))
finally:
    stp.get_neo4j_driver, ck.jira_status = _o2

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
