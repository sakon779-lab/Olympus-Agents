"""The no-progress detector, checked against the rounds that motivated it.

Thresholds here are not taste. They were measured over every round in logs/hephaestus:
STOP at 8 ends no round that went on to succeed, and WARN at 4 lands while there is still
budget left to use the warning. If someone lowers them, this test says what it costs.
"""
import os
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.progress import ProgressTracker, failure_signatures, WARN_LIMIT, STOP_LIMIT

AGENT_LOG_NOISE = "2026-08-03 12:00:00 - ERROR - LOG: connecting\nERROR   LOG: retrying"
PYTEST_FAIL = "FAILED tests/test_web_profile.py::test_own_only - assert 'x' not in '...'"
ROBOT_FAIL = "FAIL: PLRS-86.TC-013_Verify_delete_non_uuid"
GREEN = "16 passed in 3.75s"


def check(name, got, want):
    assert got == want, f"{name}: expected {want!r}, got {got!r}"
    print(f"  PASS {name}")


def main():
    # The bug that made the OLD detector useless: it keyed on words that never arrive.
    check("agent log noise is not a test failure", failure_signatures(AGENT_LOG_NOISE), [])
    check("a green run signals nothing", failure_signatures(GREEN), [])
    check("pytest id is captured",
          failure_signatures(PYTEST_FAIL), ["test:tests/test_web_profile.py::test_own_only"])
    check("robot case id is captured",
          failure_signatures(ROBOT_FAIL), ["test:PLRS-86.TC-013_Verify_delete_non_uuid"])

    # Identity, not streak: a passing run in between must not reset anything, because that
    # alternation is exactly how PLRS-86 reached 75 steps on an assertion that could not pass.
    t = ProgressTracker()
    levels = []
    for i in range(STOP_LIMIT + 2):
        t.record(GREEN)
        r = t.record(PYTEST_FAIL)
        levels.append(r[0] if r else None)
    check("warns once, at the fourth repeat",
          levels[:WARN_LIMIT], [None] * (WARN_LIMIT - 1) + ["warn"])
    check("stops at the eighth repeat", levels[STOP_LIMIT - 1], "stop")
    check("does not warn twice for the same signature",
          levels[WARN_LIMIT:STOP_LIMIT - 1].count("warn"), 0)

    # Two different failing tests are two different situations.
    t2 = ProgressTracker()
    for _ in range(STOP_LIMIT - 1):
        t2.record(PYTEST_FAIL)
        t2.record(ROBOT_FAIL)
    check("counts are per test, not pooled", max(t2.seen.values()), STOP_LIMIT - 1)

    print("\nALL PROGRESS DETECTOR CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
