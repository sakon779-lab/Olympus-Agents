"""No-LLM checks for the amend-scope gate (layers 2 and 3).

Layer 1 shipped 2026-07-31 and only REPORTS what a regenerate did. Layers 2 and 3 were designed
then and deliberately deferred until enough cards had shown what "amending delivered work" really
looks like. Four did: PLRS-62 (add 5 cases to 18 delivered ones — finished by hand to avoid the
churn), PLRS-81 (rename a field across merged suites), PLRS-95 (retire two suites), PLRS-103
(change page copy two other suites assert).

    python evals/test_amend_scope.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.artifact_diff import (  # noqa: E402
    check_amend_scope,
    diff_by_key,
    rows_by_case_id,
)

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def row(case_id, expected):
    return {"CaseID": case_id, "ExpectedResult": expected}


DELIVERED = [row("TC-001", "201 Created"),
             row("TC-002", "400 Invalid coordinates"),
             row("TC-003", "404 Lot not found")]


def scope_for(new_rows, allowed=None):
    return check_amend_scope(diff_by_key(rows_by_case_id(DELIVERED),
                                         rows_by_case_id(new_rows)), allowed)


print("=== additions are always allowed ===")

check("adding a case to an untouched set passes",
      scope_for(DELIVERED + [row("TC-004", "200 OK")]) == [])

check("re-saving the identical CSV passes",
      scope_for(list(DELIVERED)) == [])

check("adding several cases still passes with no declaration",
      scope_for(DELIVERED + [row("TC-004", "a"), row("TC-005", "b")]) == [])


print("\n=== the PLRS-62 shape: a regenerate that churns delivered rows ===")

churned = [row("TC-001", "201 Created"),
           row("TC-002", "400 Bad Request"),          # silently reworded
           row("TC-003", "404 Lot not found"),
           row("TC-004", "200 OK")]                    # the case the card was actually for
problems = scope_for(churned)
check("a reworded delivered case is caught", any("TC-002" in p and "CHANGED" in p for p in problems))
check("the untouched cases are not reported", not any("TC-001" in p or "TC-003" in p
                                                      for p in problems))
check("the new case is not reported", not any("TC-004" in p for p in problems))

dropped = [row("TC-001", "201 Created"), row("TC-004", "200 OK")]
problems = scope_for(dropped)
check("dropped delivered cases are caught",
      {"TC-002", "TC-003"} <= {p.split()[0] for p in problems})
check("a drop is reported as REMOVED, not CHANGED",
      all("REMOVED" in p for p in problems))


print("\n=== declaring the scope lets the change through ===")

check("a declared case may be changed",
      scope_for(churned, allowed=["TC-002"]) == [])

check("a declared case may be removed",
      scope_for(dropped, allowed=["TC-002", "TC-003"]) == [])

check("declaring one case does not license changing another",
      any("TC-003" in p for p in scope_for(dropped, allowed=["TC-002"])))

check("whitespace and blanks in the declaration are ignored",
      scope_for(churned, allowed=[" TC-002 ", "", None]) == [])


print("\n=== the retry trap: the baseline is what was DELIVERED ===")

# A round-2 retry rewrites its own round-1 draft, which is sitting on disk. Gating against disk
# would refuse every retry the pipeline is designed to allow — so the baseline comes from
# origin/main, and this is the check that the comparison is against the right thing at all.
draft_round_1 = [row("TC-001", "wrong"), row("TC-002", "also wrong")]
check("comparing against a DRAFT would flag a legitimate retry (why disk is not the baseline)",
      check_amend_scope(diff_by_key(rows_by_case_id(draft_round_1),
                                    rows_by_case_id(DELIVERED)), []) != [])
check("comparing against the DELIVERED version does not",
      scope_for(list(DELIVERED)) == [])


print("\n=== fail open ===")

check("no baseline (empty) means nothing to violate",
      check_amend_scope(diff_by_key({}, rows_by_case_id(DELIVERED)), []) == [])


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} CHECK(S) FAILED")
    for f in FAILURES:
        print("   -", f)
    sys.exit(1)
print("ALL AMEND-SCOPE CHECKS PASSED")
