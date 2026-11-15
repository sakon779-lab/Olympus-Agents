# -*- coding: utf-8 -*-
"""Offline unit tests for Athena's structured-rows pipeline (no LLM needed).

Run after any change to agents/athena/agent.py:
    python evals/test_athena_unit.py
"""
import sys
import os
import csv
import io
import json
import tempfile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Athena"

from agents.athena.agent import (  # noqa: E402
    _parse_rows, _validate_rows, _rows_to_csv,
    extract_test_rows_block, CSV_COLUMNS, SYSTEM_PROMPT, SKILL_RULES,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


def make_row(case_id, **overrides):
    row = {
        "CaseID": case_id,
        "TestType": "Positive",
        "Description": "Verify API creates order",
        "PreRequisites": "Execute SQL: INSERT INTO users (id) VALUES (<dynamic_id>);",
        "Steps": "Call POST /api/v1/checkout with JSON {'user_id': <dynamic_id>}",
        "ExpectedResult": "HTTP 201 Created. JSON contains {'order_status': 'COMPLETED'}",
        "Post-Assertions": "Execute SQL: SELECT count(*) FROM orders WHERE user_id = <dynamic_id> -> Expected: 1",
        "Teardown": "Execute SQL: DELETE FROM users WHERE id = <dynamic_id>;",
    }
    row.update(overrides)
    return row


print("== 1. roundtrip: nasty payloads survive csv.writer -> csv.reader ==")
nasty = make_row(
    "TC-001",
    TestType="Negative",
    Description='Verify API rejects XSS with alert("xss") payload',
    Steps="Call POST /api with JSON {'product_id': '<script>alert(\"xss\")</script>'}",
    ExpectedResult="HTTP 400 Bad Request. JSON contains {'detail': 'invalid input'}",
)
multi = make_row(
    "TC-002",
    Steps=["Call POST /api {'a': 1}", "Call POST /api {'a': 1} again (idempotency)"],
    ExpectedResult=["HTTP 201 Created. JSON contains {'s': 'OK'}",
                    "HTTP 409 Conflict. JSON contains {'detail': 'dup, conflict'}"],
)
rows = [nasty, multi]
check("validate ok", _validate_rows(rows) == [], str(_validate_rows(rows)))
csv_text = _rows_to_csv(rows)
parsed = list(csv.reader(io.StringIO(csv_text)))
check("header", parsed[0] == CSV_COLUMNS, str(parsed[0]))
check("row count", len(parsed) == 3)
check("all rows 9 cols (8 + Covers)", all(len(r) == 9 for r in parsed[1:]))
check("double-quote payload intact",
      parsed[1][4] == "Call POST /api with JSON {'product_id': '<script>alert(\"xss\")</script>'}",
      repr(parsed[1][4]))
check("multi-step joined with |",
      parsed[2][4] == "Call POST /api {'a': 1} | Call POST /api {'a': 1} again (idempotency)",
      repr(parsed[2][4]))
check("comma in cell survives", "dup, conflict" in parsed[2][5])

print("== 2. validator catches errors ==")
bad = [
    make_row("TC-001", TestType="Security"),                      # invalid type
    make_row("TC-001", ExpectedResult="HTTP 400 Bad Request"),    # dup id + missing JSON contains
    make_row("TC-003", Teardown="", Extra="boom"),                # empty field + unknown field
]
errs = _validate_rows(bad)
joined = "\n".join(errs)
check("invalid TestType", "TestType='Security'" in joined, joined)
check("missing JSON contains", "missing 'JSON contains" in joined)
check("duplicate CaseID", "Duplicate CaseID" in joined)
check("empty field", "Missing/empty fields" in joined)
check("unknown field", "Unknown fields" in joined)
check("empty list", _validate_rows([]) != [])

print("== 3. _parse_rows ==")
r, e = _parse_rows(json.dumps(rows))
check("json array parses", r is not None and e is None and len(r) == 2)
r, e = _parse_rows("```json\n" + json.dumps(rows) + "\n```")
check("fenced json parses", r is not None and len(r) == 2)
r, e = _parse_rows("[{'CaseID': 'TC-001', 'TestType': 'Positive'}]")  # python-literal style
check("python-dict style parses", r is not None and len(r) == 1)
r, e = _parse_rows("CaseID,TestType,Description\nTC-001,Positive,x")
check("raw csv -> rows None (legacy path)", r is None and e is None)
r, e = _parse_rows('[{"CaseID": "TC-001",}]')  # trailing comma -> ast.literal_eval accepts
check("trailing comma tolerated (python-literal)", r is not None and len(r) == 1)
r, e = _parse_rows('[{"CaseID": "TC-001"')  # truncated -> broken
check("broken array gives parse error", r is None and e is not None, repr(e))

print("== 4. extract_test_rows_block ==")
llm_output = (
    'I will save the design now.\n\n'
    '{ "action": "save_test_design", "args": { "filename": "SCRUM-30.csv" } }\n\n'
    "```json\n" + json.dumps(rows, indent=2) + "\n```\n"
)
block = extract_test_rows_block(llm_output)
check("fenced block extracted", block.startswith("[") and "TC-002" in block)
bare_output = (
    '{ "action": "save_test_design", "args": { "filename": "SCRUM-30.csv" } }\n\n'
    + json.dumps(rows)
)
block = extract_test_rows_block(bare_output)
check("bare array extracted", block.startswith("[") and "TC-002" in block)
check("no rows -> empty", extract_test_rows_block("nothing here { \"action\": \"x\" }") == "")

print("== 5. action JSON parser not confused by rows block ==")
from core.parser import extract_all_jsons  # noqa: E402
calls = extract_all_jsons(llm_output)
check("exactly one action", len(calls) == 1 and calls[0]["action"] == "save_test_design", str(calls))

print("== 6. save_test_design end-to-end ==")
import agents.athena.agent as agent_mod  # noqa: E402
out_dir = tempfile.mkdtemp(prefix="athena_unit_")


# AGENT_WORKSPACE must be redirected too, not just TEST_DESIGN_DIR. save_test_design AUTO-DELIVERS
# on success — git_commit / git_push / create_pr against settings.AGENT_WORKSPACE — so stubbing
# only the output directory left this "offline unit test" committing in the live QA repo. It did:
# a run of this file swept an unrelated work-in-progress edit into a commit titled "Add test design
# for SCRUM-99". Pointing the workspace at an empty temp dir makes the git calls fail inside
# save_test_design's own try/except, which is exactly the "deliver manually" path it already
# handles, so the assertions below are unaffected.
work_dir = tempfile.mkdtemp(prefix="athena_unit_ws_")


class FakeSettings:
    def __getattr__(self, name):
        if name == "TEST_DESIGN_DIR":
            return out_dir
        if name == "AGENT_WORKSPACE":
            return work_dir
        return getattr(settings, name)


agent_mod.settings = FakeSettings()
# …and the KB write. save_test_design syncs its CSV into the REAL graph as part of delivery, so
# every run of this file put SCRUM-97/99 back into production Neo4j (pruned 11 Nov, back 14 Nov).
import tools.sync_test_pipeline as _stp  # noqa: E402
_real_sync, _kb_calls = _stp.sync_test_pipeline, []
_stp.sync_test_pipeline = lambda issue_key, csv_file_path: (
    _kb_calls.append(issue_key) or {"success": True, "note": "unit stub — nothing written to the KB"})
res = agent_mod.save_test_design("SCRUM-99", json.dumps(rows))
check("save ok", res.startswith("✅") and "2 test cases" in res, res)
with open(os.path.join(out_dir, "SCRUM-99.csv"), encoding="utf-8") as f:
    saved = list(csv.reader(f))
check("saved file parses to 3 rows x 9 cols", len(saved) == 3 and all(len(r) == 9 for r in saved))

res = agent_mod.save_test_design("SCRUM-98", '[{"CaseID": "TC-001"')
check("save rejects broken array", res.startswith("❌") and "could not be parsed" in res, res)
res = agent_mod.save_test_design("SCRUM-96", '[{"CaseID": "TC-001",}]')
check("save rejects incomplete row via validator", res.startswith("❌") and "Missing/empty fields" in res, res)

legacy_csv = "CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown\n" \
             "TC-001,Positive,Verify,Pre,Step,HTTP 200. JSON contains {'a': 1},Post,Tear"
res = agent_mod.save_test_design("SCRUM-97", legacy_csv)
check("legacy csv path still works", res.startswith("✅") and "1 test cases" in res, res)

# THE REAL REGRESSION: this file must leave no trace in the live QA repo. Everything above went
# through save_test_design, which auto-commits — so if the workspace stub ever stops working, the
# next run silently commits whatever happens to be uncommitted there.
_live_ws = getattr(settings, "AGENT_WORKSPACE", None)
if _live_ws and os.path.isdir(os.path.join(_live_ws, ".git")):
    import subprocess
    _head = subprocess.run(["git", "log", "-1", "--pretty=%s"], cwd=_live_ws,
                           capture_output=True, text=True).stdout.strip()
    check("no commit landed in the live QA repo",
          not _head.startswith("Add test design for SCRUM-9"), f"HEAD is: {_head!r}")
    for stray in ("SCRUM-99.csv", "SCRUM-97.csv"):
        check(f"{stray} not written to the live repo",
              not os.path.exists(os.path.join(_live_ws, "test_designs", stray)))
else:
    print("  SKIP live-repo side-effect check (workspace is not a git repo here)")

agent_mod.settings = settings
_stp.sync_test_pipeline = _real_sync
check("every save's KB write went to the stub, never the real graph",
      _kb_calls == ["SCRUM-99", "SCRUM-97"], _kb_calls)

print("== 7. prompt assembly from skill files ==")
for marker in ["CORE PHILOSOPHY", "TESTTYPE RULE", "COVERAGE CHECKLIST", "MULTI-STEP RULE",
               "TOOL SIGNATURES", "CONTENT DELIVERY RULE", "WORKFLOW (STRICT ORDER)"]:
    check(f"prompt has: {marker}", marker in SYSTEM_PROMPT)
check("skill braces are single (real)", "{'status': 'SUCCESS', 'txn_id': 'mock_txn_888'}" in SYSTEM_PROMPT)
check("no doubled braces leaked into skills", "{{" not in SKILL_RULES)

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("ALL TESTS PASSED")
