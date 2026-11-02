# -*- coding: utf-8 -*-
"""A green run must have RUN what the round wrote (ONODE-2, 2 Nov 2026).

Artemis wrote 18 Playwright specs to tests/onode_service/; the repo's gate runs the config in
tests/node_demo/ (testDir "."), so it ran health.spec alone, said "Repo gates: PASSED", and the
round was reported green with not one ONODE-2 case executed. Four links broke, four checks:

  1. the folder is the project's declaration or the legacy table — never a guess (refused)
  2. the declaration is read after a fetch, not from the clone's stale origin/main
  3. a spec that no playwright.config covers is refused at write time
  4. "Repo gates: PASSED" is not a pass when the output never names the spec that was written

No network, no node: the list runner and the declaration are stubbed.

Run: python evals/test_artemis_ran_it.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.roles as roles  # noqa: E402
import agents.artemis.agent as aa  # noqa: E402

print("== 1. the QA folder is declared or refused, never guessed ==")
orig_decl = roles.declared_project
try:
    roles.declared_project = lambda key: {}
    try:
        got = aa._service_for("ZZTOP-1")
        check("an undeclared project is refused", False, got)
    except ValueError as e:
        check("an undeclared project is refused", "declares no QA folder" in str(e), e)
        check("...and the refusal names the fix", '"qa"' in str(e) and "ARTEMIS_SERVICE_ZZTOP" in str(e), e)
    check("the legacy pilots keep their folder", aa._service_for("PLRS-1") == "parking_service")
    roles.declared_project = lambda key: {"qa": {"service": "node_demo"}}
    check("a declaration wins", aa._service_for("ONODE-2") == "node_demo")
    os.environ["ARTEMIS_SERVICE_ONODE"] = "elsewhere"
    check("...and this machine's env wins over it", aa._service_for("ONODE-2") == "elsewhere")
finally:
    os.environ.pop("ARTEMIS_SERVICE_ONODE", None)
    roles.declared_project = orig_decl

src = open(os.path.join(ROOT, "agents", "artemis", "agent.py"), encoding="utf-8").read()
entry = src.split("def run_artemis_task", 1)[1].split("_run_loop(", 1)[0]
check("run_artemis_task refuses BEFORE the loop starts", "_service_for(" in entry and "Artemis refused" in entry)

print("\n== 2. the declaration is read after a fetch ==")
rsrc = open(os.path.join(ROOT, "core", "roles.py"), encoding="utf-8").read()
body = rsrc.split("def _declared_stacks", 1)[1].split("\ndef ", 1)[0]
check("_declared_stacks fetches origin main before git show",
      "git fetch --quiet origin main" in body
      and body.index("git fetch --quiet origin main") < body.index("git show"), body[:300])

print("\n== 3. a spec no playwright.config covers is refused at write time ==")
import core.tools.file_ops as fo  # noqa: E402

with tempfile.TemporaryDirectory() as repo:
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(os.path.join(repo, "tests", "node_demo"))
    os.makedirs(os.path.join(repo, "tests", "onode_service"))
    open(os.path.join(repo, "tests", "node_demo", "playwright.config.ts"), "w").write("export default {}")
    ran = []
    orig_runner = fo._playwright_list_runner
    fo._playwright_list_runner = lambda cmd, cwd: (ran.append(cmd), types.SimpleNamespace(
        returncode=0, stdout="Total: 1 test in 1 file", stderr=""))[1]
    try:
        out = fo._playwright_write_guard(os.path.join(repo, "tests", "onode_service", "ONODE-2.spec.ts"),
                                         "test('x', async () => {})")
        check("tests/onode_service/ONODE-2.spec.ts is REJECTED", out and "REJECTED" in out, out)
        check("...naming the config it should sit under",
              out and "tests/node_demo/playwright.config.ts" in out, out)
        out = fo._playwright_write_guard(os.path.join(repo, "tests", "node_demo", "ONODE-2.spec.ts"),
                                         "test('x', async () => {})")
        check("tests/node_demo/ONODE-2.spec.ts goes through to --list", out is None and ran, (out, ran))
    finally:
        fo._playwright_list_runner = orig_runner

with tempfile.TemporaryDirectory() as repo:
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(os.path.join(repo, "tests"))
    out = fo._playwright_write_guard(os.path.join(repo, "tests", "a.spec.ts"), "x")
    check("a repo with no Playwright config at all is not judged (fail open)", out is None, out)

print("\n== 4. PASSED is a pass only when the run collected what was written ==")
from core.guard_hooks import tests_must_pass_after  # noqa: E402
from core.guard_runtime import GuardCtx, Note  # noqa: E402

state = {}


def after(action, args, output):
    return tests_must_pass_after(GuardCtx("Artemis", action, args, "playwright", state, {},
                                          {"output": output}))


after("write_file", {"file_path": "tests/onode_service/ONODE-2.spec.ts"}, "✅ File Written")
v = after("run_project_checks", {}, "Repo gates: PASSED\n- node_demo-e2e: passed\n"
          "  ✓  1 health.spec.ts:3:5 › GET /health")
check("the ONODE-2 run (only health.spec in the output) is NOT a pass", state.get("passed") is False, state)
check("...and Artemis is told why", isinstance(v, Note) and "ONODE-2.spec.ts" in v.text, v)

state.clear()
after("write_file", {"file_path": "tests/node_demo/ONODE-2.spec.ts"}, "✅ File Written")
v = after("run_project_checks", {}, "Repo gates: PASSED\n  ✓  1 ONODE-2.spec.ts:11:7 › TC-001 …")
check("a run that names the written spec IS a pass", state.get("passed") is True and v is None, (state, v))

state.clear()
after("write_file", {"file_path": "tests/x/PLRS-9.robot"}, "✅")
after("run_project_checks", {}, "Repo gates: PASSED")
check("a .robot suite is not held to Playwright's file-name rule", state.get("passed") is True, state)

print("\n== 5. run_project_checks says WHICH test files the passing gates ran ==")
# the first version of check 4 looked for the spec name in the report — but a passing gate's
# report is one line, so the live ONODE-2 rerun was refused with the spec correctly placed
import core.tools.repo_gates as rg  # noqa: E402

orig_rg = rg.run_repo_gates
try:
    rg.run_repo_gates = lambda ws, timeout=300: {"ok": True, "declared": True, "results": [
        {"name": "node_demo-e2e", "status": "passed", "output": "19 passed (2.1s)",
         "ran": "  ✓  1 [chromium] › ONODE-2.spec.ts:5:3 › TC-001\n"
                "  ✓ 19 tests\\node_demo\\health.spec.ts:3:5 › GET /health\n  19 passed (2.1s)"}]}
    rep = aa.run_project_checks()
    check("the report lists the spec files the passing gate ran",
          "ONODE-2.spec.ts" in rep and "health.spec.ts" in rep, rep)
    state.clear()
    after("write_file", {"file_path": "tests/node_demo/ONODE-2.spec.ts"}, "✅ File Written")
    after("run_project_checks", {}, rep)
    check("...so the live ONODE-2 rerun output IS a pass", state.get("passed") is True, (state, rep))
finally:
    rg.run_repo_gates = orig_rg

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
