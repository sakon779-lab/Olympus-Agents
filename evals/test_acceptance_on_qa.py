# -*- coding: utf-8 -*-
"""contract.acceptance_on_qa — an obligation the contract's OWN qa_isolation keeps off the
functional QA stack is never at the acceptance layer (no LLM, no git, no network).

ONODE-35 r3 (8 Nov 2026): the contract lifted the rate limiter on QA (shared_state.qa_isolation:
"QA compose sets PASSES_GET_RATE_LIMIT_MAX … high enough") and still put X1/X11 ("the 61st is
429") at the acceptance layer. Covers made Athena write rows for them, Artemis's run disputed
them, and the disputes went back to Athena — who cannot move a layer.

    python evals/test_acceptance_on_qa.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import test_obligations as to  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAILURES.append(name)


C = {
    "ticket": "ONODE-35",
    "error_contract": [
        {"condition": "no passes row with that id", "status": 404, "body": {"detail": "pass not found"}},
        {"condition": "more than PASSES_GET_RATE_LIMIT_MAX requests from one source IP", "status": 429,
         "body": {"detail": "too many requests"}},
        {"condition": "the database raises", "status": 500, "body": {"detail": "internal error"}},
    ],
    "edge_cases": ["61 requests from one IP with rotated X-API-Key -> the 61st is 429",
                   "an unknown id -> 404 pass not found"],
    "business_rules": ["the rate-limit client key is the source IP; X-API-Key is never read",
                       "the read is stateful"],
    "worked_examples": [],
    "test_layers": {"X1": "both", "X2": "both", "B2": "unit"},
    "shared_state": [{"what": "the rate limiter", "qa_isolation":
                      "QA compose sets PASSES_GET_RATE_LIMIT_MAX high enough (e.g. 1000000); the "
                      "limiter is proven by unit tests, never by hammering the shared deployment"}],
}

print("== 1. what the contract itself keeps off QA ==")
check("the variables its qa_isolation names", to.lifted_on_qa(C) == {"PASSES_GET_RATE_LIMIT_MAX"}, to.lifted_on_qa(C))
bad = to.not_on_qa(C)
check("an error that needs a lifted variable, and an edge case expecting only that error's status",
      set(bad) == {"E2", "X1"}, bad)
check("…while a 404 edge case (a status other errors also produce) stays testable", "X2" not in bad)

print("\n== 2. the save gate ==")
errs = to.acceptance_not_on_qa(C)
check("E2 (default layer both) and X1 (both) are refused with the fix named",
      len(errs) == 2 and all('"unit"' in e and "QA cannot show it" in e for e in errs), errs)
fixed = dict(C, test_layers={"X1": "unit", "X2": "both", "B2": "unit", "E2": "unit"})
check("…and pass once test_layers puts them at unit", to.acceptance_not_on_qa(fixed) == [], to.acceptance_not_on_qa(fixed))
check("a contract without qa_isolation is never judged", to.acceptance_not_on_qa(dict(C, shared_state=[])) == [])
check("a fault QA cannot induce (E3, 'the database raises') is NOT claimed computable — the dispute route names it",
      "E3" not in bad)

print("\n== 3. a move this rule forces does not count against revision.acceptance_kept ==")
import core.tools.apollo_client as ac  # noqa: E402
from agents.prometheus import agent as pm  # noqa: E402
_orig = ac.get_design_contract
try:
    published = dict(C, test_layers={"X1": "both", "X2": "both", "B1": "both", "B2": "unit"})
    ac.get_design_contract = lambda key: published
    # published acceptance: E1, E2, E3, X1, X2, B1 (6); the revision moves E2, X1 (forced) + E3 → 1 of 4 judged
    rev = dict(C, test_layers={"X1": "unit", "X2": "both", "B1": "both", "B2": "unit", "E2": "unit", "E3": "unit"})
    check("forced moves are not 'more than half'", pm._check_acceptance_kept(rev) == [], pm._check_acceptance_kept(rev))
    rev2 = dict(rev, test_layers=dict(rev["test_layers"], X2="unit", B1="unit"))
    check("…but moving the testable ones still is", pm._check_acceptance_kept(rev2) != [])
finally:
    ac.get_design_contract = _orig

print("\n== 3b. a Mock reply's id is this row's own (8 Nov 2026: txn_1 shared by ONODE-8 and ONODE-12) ==")
from core.config import settings as _st  # noqa: E402
_st.CURRENT_AGENT_NAME = "Athena"
from agents.athena.agent import _validate_parallel_safe  # noqa: E402
row = {"CaseID": "TC-005", "PreRequisites": "Mock POST /charge to return HTTP 200 with JSON {'status': 'SUCCESS', 'txn_id': 'txn_1'}",
       "Post-Assertions": "None"}
errs = _validate_parallel_safe([row])
check("a constant id in a Mock reply is refused", len(errs) == 1 and "txn_id='txn_1'" in errs[0], errs)
ok = dict(row, PreRequisites=row["PreRequisites"].replace("'txn_1'", "'txn_<dynamic_id>'"))
check("…'txn_<dynamic_id>' passes", _validate_parallel_safe([ok]) == [])
empty = dict(row, PreRequisites=row["PreRequisites"].replace("'txn_1'", "'  '"))
check("…an empty/whitespace id (the validation case) passes", _validate_parallel_safe([empty]) == [])

print("\n== 4. registered and declared ==")
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402
check("contract.acceptance_on_qa is registered and Prometheus declares it",
      "contract.acceptance_on_qa" in REGISTRY and "contract.acceptance_on_qa" in load_role("Prometheus").guardrails)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ acceptance-on-QA checks passed")
