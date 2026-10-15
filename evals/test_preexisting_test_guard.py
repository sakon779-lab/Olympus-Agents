"""No-LLM eval: Hephaestus's escalation tells a test it wrote apart from one that was already there.

"fix the TEST" is right for a test this round wrote (PLRS-8/13) and wrong for one already on
origin/main — that one is the spec (SOB2's rule invariants). _preexisting_failing_tests decides
which is which from git, at function level. Builds a throwaway repo; no network, no model.

    python evals/test_preexisting_test_guard.py
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agents.hephaestus.agent import _preexisting_failing_tests  # noqa: E402

failures = []


def check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


with tempfile.TemporaryDirectory() as ws:
    git("init", "-q", cwd=ws)
    git("config", "user.email", "eval@olympus.dev", cwd=ws)
    git("config", "user.name", "eval", cwd=ws)
    os.makedirs(os.path.join(ws, "tests"))
    with open(os.path.join(ws, "tests", "test_rules.py"), "w") as f:
        f.write("def test_invariant_holds():\n    assert True\n\n"
                "class TestQuota:\n    async def test_quota_is_five(self):\n        assert True\n")
    git("add", ".", cwd=ws)
    git("commit", "-q", "-m", "spec", cwd=ws)
    git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=ws)
    # this round appends a new test to the SAME file — appending is normal, and it may be the buggy one
    with open(os.path.join(ws, "tests", "test_rules.py"), "a") as f:
        f.write("\ndef test_new_by_agent():\n    assert False\n")

    out = ("FAILED tests/test_rules.py::test_invariant_holds - AssertionError\n"
           "FAILED tests/test_rules.py::TestQuota::test_quota_is_five - assert 4 == 5\n"
           "FAILED tests/test_rules.py::test_new_by_agent - assert False\n"
           "FAILED tests/test_brand_new_file.py::test_x[case-1] - E\n")
    got = _preexisting_failing_tests(out, ws)
    check("a test function on origin/main is pinned", "tests/test_rules.py::test_invariant_holds" in got)
    check("a method inside a class (async) is pinned", "tests/test_rules.py::test_quota_is_five" in got)
    check("a test appended this round to an existing file is NOT pinned",
          not any("test_new_by_agent" in g for g in got))
    check("a test in a file that is not on main is NOT pinned", not any("brand_new" in g for g in got))
    check("no FAILED lines -> nothing pinned", _preexisting_failing_tests("3 passed", ws) == [])
    check("not a git repo -> [] (old escalation applies)",
          _preexisting_failing_tests(out, tempfile.gettempdir()) == [])

print("\n✅ all checks passed" if not failures else f"\n❌ {len(failures)} failed")
sys.exit(1 if failures else 0)
