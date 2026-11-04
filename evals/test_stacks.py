# -*- coding: utf-8 -*-
"""A project picks its stack; the agent's prompt, tools and guards follow (1 Nov 2026).

user: "system prompt ต้องเป็นกลางๆ ตาม role ไม่มีอะไรฝังยึด เช่น python หรือ robot framework … ถ้า test
อยากให้เป็น playwright ก็ไปหยิบ skill มาให้เหมาะ" — the role layers are neutral, the stack layer is
chosen per project. This eval drives the REAL code under the playwright stack (no node needed —
the Playwright CLI is stubbed at its one seam):

  1. the write guard: a spec `npx playwright test --list` rejects is refused; a good one passes;
     0 tests is refused; no node = fail open; files that are not specs, or not under a
     playwright.config, are never checked
  2. Artemis under playwright: the routing note names a .spec.ts, the system prompt is the
     Playwright one, git_commit is BLOCKED until run_project_checks reports PASSED, then allowed,
     and writing the spec again invalidates the pass

    python evals/test_stacks.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="stacks_eval_")
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
import core.tools.file_ops as fo  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


print("== 1. Playwright write guard (npx stubbed) ==")
root = tempfile.mkdtemp(prefix="pw_guard_")
os.makedirs(os.path.join(root, "tests", "svc"))
open(os.path.join(root, "playwright.config.ts"), "w").write("export default {}\n")
spec = os.path.join(root, "tests", "svc", "PLRS-1.spec.ts")
CALLS = []


def runner(result):
    def run(cmd, cwd):
        CALLS.append((cmd, cwd, sorted(os.listdir(os.path.join(root, "tests", "svc")))))
        if isinstance(result, Exception):
            raise result
        return types.SimpleNamespace(returncode=result[0], stdout=result[1], stderr="")
    return run


orig = fo._playwright_list_runner
try:
    fo._playwright_list_runner = runner((1, "Error: SyntaxError: Unexpected token (3:5)"))
    out = fo._playwright_write_guard(spec, "test('x', async () => { oops")
    check("a spec playwright cannot compile is refused", out and "REJECTED" in out and "SyntaxError" in out, out)
    cmd, cwd, listing = CALLS[-1]
    check("ran `npx playwright test --list` at the config root",
          cmd[:4] == ["npx", "playwright", "test", "--list"] and os.path.samefile(cwd, root), (cmd, cwd))
    check("checked the NEW content in a temp spec beside the target", any("olympus-check" in f for f in listing), listing)
    check("the temp spec is removed afterwards", not any("olympus-check" in f for f in os.listdir(os.path.dirname(spec))))

    fo._playwright_list_runner = runner((0, "Listing tests:\n  PLRS-1.spec.ts:3:1 › TC-001 ok\nTotal: 1 test in 1 file"))
    check("a spec that collects passes", fo._playwright_write_guard(spec, "test('TC-001', async () => {})") is None)

    fo._playwright_list_runner = runner((0, "Total: 0 tests in 0 files"))
    out = fo._playwright_write_guard(spec, "// nothing yet")
    check("a spec with zero tests is refused", out and "REJECTED" in out, out)

    fo._playwright_list_runner = runner(FileNotFoundError("npx"))
    check("no node/npx on the machine = fail open", fo._playwright_write_guard(spec, "anything") is None)

    CALLS.clear()
    fo._playwright_list_runner = runner((1, "should not run"))
    check("a non-spec file is never checked", fo._playwright_write_guard(
        os.path.join(root, "tests", "svc", "helpers.ts"), "x") is None and not CALLS)
    loose = tempfile.mkdtemp(prefix="pw_noconfig_")
    check("a spec with no playwright.config above it is never checked", fo._playwright_write_guard(
        os.path.join(loose, "a.spec.ts"), "x") is None and not CALLS)
    check("the guard is chained into every write", "_playwright_write_guard(full_path, new_content)"
          in open(fo.__file__, encoding="utf-8").read())
finally:
    fo._playwright_list_runner = orig
    shutil.rmtree(root, ignore_errors=True)

print("\n== 2. Artemis under the playwright stack ==")
os.environ["ARTEMIS_STACK"] = "playwright"
settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as aa  # noqa: E402

SPEC = "```ts\nimport { test, expect } from '@playwright/test';\ntest('TC-001 ok', async () => {});\n```\n"
replies = [
    SPEC + '{"action": "write_file", "args": {"file_path": "tests/parking_service/PLRS-9.spec.ts"}}',
    '{"action": "git_commit", "args": {"message": "PLRS-9: suite"}}',
    '{"action": "run_project_checks", "args": {}}',
    '{"action": "git_commit", "args": {"message": "PLRS-9: suite"}}',
    SPEC + '{"action": "write_file", "args": {"file_path": "tests/parking_service/PLRS-9.spec.ts"}}',
    '{"action": "git_push", "args": {}}',
    '{"action": "task_complete", "args": {"summary": "PLRS-9 automated"}}',
]
seen, executed = [], []
aa.query_qwen_with_retry = lambda history, **kw: seen.append([dict(m) for m in history]) or replies[len(seen) - 1]


def fake_tool(action, args):
    executed.append(action)
    if action == "run_project_checks":
        # a real list reporter names every spec it ran — a PASS that does not name the written
        # spec is not a pass (evals/test_artemis_ran_it.py)
        return {"success": True, "output": "Repo gates: PASSED\n- playwright: passed\n"
                                           "  ✓  1 PLRS-9.spec.ts:3:1 › TC-001"}
    return {"success": True, "output": f"✅ {action} ok"}


aa.execute_tool_dynamic = fake_tool
out = aa.run_artemis_task("Automate the test cases for ticket PLRS-9 against the deployed QA env.",
                          job_id="stacks_eval_artemis")
system, first_user = seen[0][0]["content"], seen[0][1]["content"]
check("system prompt is the Playwright one", "Playwright Test" in system and "search_robot_syntax" not in system)
check("routing note names the .spec.ts and no config.robot",
      "tests/parking_service/PLRS-9.spec.ts" in first_user and "config.robot" not in first_user, first_user[-400:])
check("git_commit before a green run was BLOCKED, not executed", executed[:2] == ["write_file", "run_project_checks"],
      executed)
check("the block message names the stack's runner", any(
    "run_project_checks" in m["content"] and "BLOCKED" in m["content"] for m in seen[2] if m["role"] == "user"))
check("after 'Repo gates: PASSED' the commit ran", executed[2:3] == ["git_commit"], executed)
check("re-writing the spec invalidated the pass: git_push blocked",
      executed[3:] == ["write_file"] and "git_push" not in executed, executed)
# the spec was rewritten after the green run and never re-run: the round ENDS, but it is not a
# pass — the chain must read it as one that failed (ONODE-14: a red round recorded as tests.passed)
check("round completed, and reported as NOT a pass (its last suite run was invalidated)",
      out.startswith("⛔ NOT A PASS") and "PLRS-9 automated" in out, out)
os.environ.pop("ARTEMIS_STACK")

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
