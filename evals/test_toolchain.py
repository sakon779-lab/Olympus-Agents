# -*- coding: utf-8 -*-
"""Hephaestus's LOOP is stack-neutral: the stack's toolchain decides what a test run is, what is
source and how to read a failure — not a hardcoded "pytest" and "src/" (2 Nov 2026).

What was wrong before: the prompt went neutral on 1 Nov but the loop still counted a test run
only when the command contained "pytest" and a file as source only under src/ or app/. On a
Node/TypeScript repo a failing `npx vitest run` was never counted (no intervention, no TDD wall),
every hint said "pytest" and "src/main.py", and the escalation could never tell a test the round
wrote from one already on main.

This eval proves, without a network or an LLM:
  1. toolchain resolution: stack default → repo .olympus/project.json override; a bad
     declaration is LOUD (unknown key, wrong type, unknown result format)
  2. classification and result parsing for pytest and vitest output
  3. the python-fastapi toolchain reproduces the old hardcoded behaviour
  4. the REAL Hephaestus loop on node-ts, driven by a scripted model against a real git repo:
     a failing vitest run is counted, the intervention quotes vitest's own error lines, the
     endpoint-first hint fires before any source is written and goes away after, a test
     already on origin/main is pinned as the spec, a dev server is refused naming the stack's
     test command, tests-only delivery is refused naming the stack's source roots, and real
     work + a PR is accepted
  5. write guards follow the registry's stacks= (no second list) and the infra guard uses the
     stack's own dependency manifests
  6. an invalid repo declaration ends the round with its reason

    python evals/test_toolchain.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="toolchain_eval_ckpt_")

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:400]))


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


def put(cwd, rel, text):
    full = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    io.open(full, "w", encoding="utf-8").write(text)


from core.toolchain import Toolchain, load  # noqa: E402

print("== 1. resolution: stack default, repo override, loud on a bad declaration ==")
node = load("Hephaestus", "node-ts")
check("node-ts: vitest, src/lib roots, npm install", node.runner == "vitest" and node.source_roots == ["src", "lib"]
      and node.setup == ["npm install --no-audit --no-fund"] and node.origin.get("runner") == "stack", node)
py = load("Hephaestus", "python-fastapi")
check("python-fastapi: pytest, src/app roots, conftest fixtures", py.runner == "pytest"
      and py.source_roots == ["src", "app"] and py.fixtures_file == "tests/conftest.py")
check("a stack with no folder = neutral defaults (exit code is the verdict)",
      load("Hephaestus", "godot-node").results == "exit-code" and load("Hephaestus", "godot-node").runner == "tests")
repo = tempfile.mkdtemp(prefix="tc_repo_")
put(repo, ".olympus/project.json", json.dumps({"stack": {"app": "node-ts"},
                                                "toolchain": {"runner": "jest", "test": "npx jest",
                                                              "results": "jest", "source_roots": "app"}}))
over = load("Hephaestus", "node-ts", repo)
check("the repo overrides key by key (jest), the rest stays the stack's",
      over.runner == "jest" and over.test == "npx jest" and over.origin["runner"] == "repo"
      and over.source_roots == ["app"] and over.fence == "ts" and over.origin["fence"] == "stack", over)
for bad, why in (({"test_flies": ["x"]}, "unknown toolchain key"), ({"setup": 3}, "must be list"),
                 ({"results": "mocha"}, "results 'mocha'")):
    put(repo, ".olympus/project.json", json.dumps({"toolchain": bad}))
    try:
        load("Hephaestus", "node-ts", repo)
        check(f"bad declaration {bad} is refused", False, "no error")
    except ValueError as e:
        check(f"bad declaration {bad} is refused ({why})", why in str(e), e)
put(repo, ".olympus/project.json", "{not json")
try:
    load("Hephaestus", "node-ts", repo)
    check("unreadable project.json is loud", False)
except ValueError:
    check("unreadable project.json is loud", True)

print("\n== 2. what is source, what is a test ==")
for path, want in (("src/sum.ts", "source"), ("lib/money.ts", "source"), ("src/sum.test.ts", "test"),
                   ("tests/sum.test.ts", "test"), ("__tests__/a.ts", "test"), ("package.json", "config"),
                   ("README.md", "config"), ("server/answer/index.mjs", "source")):
    check(f"node-ts: {path} → {want}", node.classify(path) == want, node.classify(path))
for path, want in (("src/routers/contest.py", "source"), ("tests/conftest.py", "test"),
                   ("tests/test_lots.py", "test"), ("app/main.py", "source"), ("pytest.ini", "config"),
                   ("requirements.txt", "config")):
    check(f"python-fastapi: {path} → {want}", py.classify(path) == want, py.classify(path))
check("node-ts test commands: vitest, npm test — not pytest",
      node.is_test_command("npx vitest run tests/a.test.ts") and node.is_test_command("npm test")
      and not node.is_test_command("pytest tests/"))
check("python-fastapi test commands: pytest only (as before)",
      py.is_test_command("pytest -q tests/test_x.py") and not py.is_test_command("npx vitest run"))
check("blocking commands are the stack's", node.is_blocking("npm run dev") and not node.is_blocking("npx vitest run")
      and py.is_blocking("uvicorn src.main:app") and not py.is_blocking("pytest"))

VITEST_FAIL = """ RUN  v2.1.8 D:/ws

 ❯ tests/sum.test.ts (2 tests | 1 failed) 5ms
   × sum > adds two numbers 3ms
     → expected 3 to be 4 // Object.is equality

 FAIL  tests/sum.test.ts > sum > adds two numbers
AssertionError: expected 3 to be 4 // Object.is equality
 ❯ tests/sum.test.ts:5:23

 Test Files  1 failed (1)
      Tests  1 failed | 1 passed (2)"""
WRAPPED_FAIL = "[ERROR] Command Failed (Exit Code 1):\n" + VITEST_FAIL + "\nERROR LOG:\n"
WRAPPED_PASS = "[SUCCESS] Command Success:\n RUN  v2.1.8\n\n Test Files  1 passed (1)\n      Tests  2 passed (2)"
vr = node.parser
check("vitest: a failing run (exit 1) is a failure, a passing run is not",
      vr.failed(WRAPPED_FAIL) and not vr.failed(WRAPPED_PASS))
check("vitest: recognised as a test run's output", vr.recognizes(WRAPPED_FAIL) and vr.recognizes(WRAPPED_PASS))
check("vitest: failing test id", vr.failing_tests(VITEST_FAIL) == [("tests/sum.test.ts", "adds two numbers")],
      vr.failing_tests(VITEST_FAIL))
check("vitest: the error lines are the runner's own", any("AssertionError: expected 3 to be 4" in ln
                                                            for ln in vr.error_lines(VITEST_FAIL)))
check("vitest: failed count", vr.failed_count(VITEST_FAIL) == 1)
check("vitest: a test is 'defined' by its quoted name", vr.defines("it('adds two numbers', () => {})", "adds two numbers"))
pr = py.parser
PYTEST_FAIL = "FAILED tests/test_x.py::test_a - assert 1 == 2\nE   assert 1 == 2\n=== FAILURES ===\n1 failed, 2 passed"
check("pytest: unchanged reading (FAILURES header, E lines, FAILED ids, summary)",
      pr.failed(PYTEST_FAIL) and pr.error_lines(PYTEST_FAIL)[0].startswith("FAILED")
      and pr.failing_tests(PYTEST_FAIL) == [("tests/test_x.py", "test_a")] and pr.summary_failed(PYTEST_FAIL)
      and not pr.summary_failed("6 passed, 1 warning (errors.pydantic.dev)"))

print("\n== 3. the REAL loop on node-ts ==")
tmp = tempfile.mkdtemp(prefix="toolchain_loop_")
bare = os.path.join(tmp, "app.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
ws = os.path.join(tmp, "ws")
git(tmp, "clone", "-q", bare, ws)
put(ws, "package.json", '{"name": "app", "type": "module", "scripts": {"test": "vitest run"}}\n')
put(ws, "src/sum.ts", "export const sum = (a: number, b: number) => a - b;\n")
put(ws, "tests/sum.test.ts", "import { sum } from '../src/sum';\nit('adds two numbers', () => expect(sum(1, 3)).toBe(4));\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "init")
git(ws, "push", "-q", "origin", "main")
git(ws, "checkout", "-q", "-b", "feature/NODE-1-hephaestus-x")

os.environ["HEPHAESTUS_STACK"] = "node-ts"
from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Hephaestus"
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
import agents.hephaestus.agent as ha  # noqa: E402

ha.run_repo_gates = lambda workspace: {"ok": True, "results": [], "declared": True}
PRS = {"n": 1}
ha._open_pr_count = lambda workspace, branch: PRS["n"]
ha.TOOLS["git_setup_workspace"] = lambda **kw: "✅ Workspace Ready!"
RUNS = []


def fake_run(command, **kw):
    RUNS.append(command)
    if "vitest" in command:
        return "❌ Command Failed (Exit Code 1):\n" + VITEST_FAIL + "\nERROR LOG:\n"
    return "✅ Command Success:\n"


ha.TOOLS["run_command"] = fake_run
script, seen = [], []


def llm(history, **kw):
    seen.append(str(history[-1].get("content", "")))
    return script.pop(0)


ha.query_qwen_with_retry = llm
TEST_BLOCK = "```ts\nit('subtracts', () => expect(1).toBe(1));\n```\n"
SRC_BLOCK = "```ts\nexport const sum = (a: number, b: number) => a + b;\n```\n"
vitest = '{"action": "run_command", "args": {"command": "npx vitest run tests/sum.test.ts"}}'
script[:] = [
    '{"action": "git_setup_workspace", "args": {"issue_key": "NODE-1"}}',
    TEST_BLOCK + '{"action": "write_file", "args": {"file_path": "tests/extra.test.ts", "content": "LAST_CODE_BLOCK"}}',
    vitest,                                                     # fail 1
    vitest,                                                     # fail 2 → intervention (no source yet)
    SRC_BLOCK + '{"action": "write_file", "args": {"file_path": "src/sum.ts", "content": "LAST_CODE_BLOCK"}}',
    vitest,                                                     # fail 3 → escalation, test pinned
    '{"action": "run_command", "args": {"command": "npm run dev"}}',
    '{"action": "task_complete", "args": {"summary": "done"}}',
]
out = ha.run_hephaestus_task("Implement NODE-1", job_id="toolchain_eval_1", max_steps=len(script))
joined = "\n".join(seen)
check("the vitest runs reached the (faked) runner", sum("vitest" in r for r in RUNS) == 3, RUNS)
check("a failing vitest run is counted → SYSTEM INTERVENTION names vitest",
      "vitest has failed 2 times in a row" in joined, joined[-1500:])
check("…and quotes vitest's own error lines", "--- actual vitest error ---" in joined
      and "AssertionError: expected 3 to be 4" in joined)
check("…with the endpoint-first hint while no SOURCE was written (stack's roots named)",
      "YOU HAVE NOT WRITTEN ANY SOURCE CODE THIS ROUND (src/ or lib/)" in joined)
third = next((s for s in seen if "vitest has failed 3 times" in s), "")
check("after src/sum.ts was written the endpoint-first hint is gone", third
      and "YOU HAVE NOT WRITTEN ANY SOURCE" not in third, third[:600])
check("the failing test already on origin/main is pinned as the spec",
      "tests/sum.test.ts::adds two numbers" in third and "already existed on origin/main" in third, third[:800])
check("a dev server is refused, pointing at the stack's test command",
      "DO NOT run 'npm run dev'" in joined and "'npx vitest run'" in joined)
check("no pytest / src/main.py anywhere the model was told", "pytest" not in joined and "src/main.py" not in joined,
      [ln for ln in joined.splitlines() if "pytest" in ln or "src/main.py" in ln][:3])

print("\n== 4. the Definition of Done on node-ts ==")
git(ws, "checkout", "-q", "--", ".")
git(ws, "clean", "-qfd")
put(ws, "tests/more.test.ts", "it('more', () => expect(1).toBe(1));\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "tests only")
seen.clear()
script[:] = ['{"action": "task_complete", "args": {"summary": "done"}}']
ha.run_hephaestus_task("Implement NODE-1", job_id="toolchain_eval_2", max_steps=1)
check("tests-only delivery is refused, naming the stack's source roots",
      any("NO source files (src/ or lib/)" in s and "src/index.ts" in s for s in seen) or
      "NO source files (src/ or lib/)" in "\n".join(m["content"] for m in
                                                     ha.checkpoint_state("toolchain_eval_2").get("history", [])),
      seen)
put(ws, "lib/money.ts", "export const cents = (x: number) => Math.round(x * 100);\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "real work under lib/")
seen.clear()
script[:] = ['{"action": "task_complete", "args": {"summary": "done"}}']
out = ha.run_hephaestus_task("Implement NODE-1", job_id="toolchain_eval_3", max_steps=1)
# Only the TURNS after the prompt (system + the task message): the prompt's own protocol text
# says "gets the message REJECTED as ambiguous", so grepping the whole history finds a rejection
# that never happened. Until 5 Nov a finished thread kept no history at all, which made this
# check pass on an empty string — it is refused empty now.
history = ha.checkpoint_state("toolchain_eval_3").get("history", [])
turns = "\n".join(str(m.get("content", "")) for m in history[2:])
check("lib/*.ts counts as source: real work + a PR is accepted",
      len(history) >= 2 and "REJECTED" not in turns and "NO source files" not in turns and not script,
      {"messages": len(history), "turns_tail": turns[-400:]})

print("\n== 5. write guards follow the registry; infra uses the stack's manifests ==")
from core.tools import file_ops as fo  # noqa: E402
check("node-ts: the pytest-collect guard does not run", fo._guard_applies("tool.pytest_collect") is False)
check("node-ts: package-lock.json is infrastructure", "INFRASTRUCTURE" in (fo._infra_write_guard(os.path.join(ws, "package-lock.json")) or ""))
check("node-ts: requirements.txt is not (no Python here)", fo._infra_write_guard(os.path.join(ws, "requirements.txt")) is None)
check("node-ts: Dockerfile is infrastructure on every stack", fo._infra_write_guard(os.path.join(ws, "Dockerfile")) is not None)
os.environ["HEPHAESTUS_STACK"] = "python-fastapi"
check("python-fastapi: the pytest-collect guard runs", fo._guard_applies("tool.pytest_collect") is True)
check("python-fastapi: requirements.txt is infrastructure (as before)",
      fo._infra_write_guard(os.path.join(ws, "requirements.txt")) is not None)
settings.CURRENT_AGENT_NAME = "Athena"
check("an agent with no stack axis keeps every guard", fo._guard_applies("tool.pytest_collect") is True)
settings.CURRENT_AGENT_NAME = "Hephaestus"
os.environ["HEPHAESTUS_STACK"] = "node-ts"

print("\n== 6. an invalid repo declaration ends the round with its reason ==")
put(ws, ".olympus/project.json", json.dumps({"toolchain": {"runer": "vitest"}}))
script[:] = ['{"action": "read_file", "args": {"file_path": "src/sum.ts"}}']
out = ha.run_hephaestus_task("Implement NODE-1", job_id="toolchain_eval_4", max_steps=1)
check("…the round ends naming the bad key", "toolchain declaration is invalid" in str(out) and "runer" in str(out), out)
check("…before the model was even asked", script != [], script)

print("\n== 7. a NEW repo: the stack is re-read once the checkout exists ==")
import core.roles as R  # noqa: E402
os.environ.pop("HEPHAESTUS_STACK", None)
git(ws, "checkout", "-q", "--", ".")
os.remove(os.path.join(ws, ".olympus", "project.json"))
DECL = {"v": {}}                                  # no clone yet → nothing declared
orig_decl = R._declared_stacks
R._declared_stacks = lambda key: DECL["v"]


def setup_then_declare(**kw):
    DECL["v"] = {"app": "node-ts"}                # the checkout now shows .olympus/project.json
    return "✅ Workspace Ready!"


ha.TOOLS["git_setup_workspace"] = setup_then_declare
systems = []


def llm2(history, **kw):
    systems.append(history[0]["content"])
    # the whole conversation: a budget nudge can land after the tool result in the same turn
    seen.append(chr(10).join(str(m.get("content", "")) for m in history[1:]))
    return script.pop(0) if script else '{"action": "read_file", "args": {"file_path": "src/sum.ts"}}'


ha.query_qwen_with_retry = llm2
RUNS.clear()
seen.clear()
script[:] = ['{"action": "git_setup_workspace", "args": {"issue_key": "ONODE-1"}}', vitest, vitest,
             '{"action": "read_file", "args": {"file_path": "src/sum.ts"}}']
try:
    # 8 steps: room for the read after the 2nd failure (a 4-step budget ends the round first)
    ha.run_hephaestus_task("Implement ONODE-1", job_id="toolchain_eval_5", max_steps=8)
finally:
    R._declared_stacks = orig_decl
check("the round started on the role default (nothing declared yet)",
      systems and "Senior Python Developer" in systems[0], systems[:1] and systems[0][:120])
check("after setup the prompt was rebuilt for the declared stack",
      len(systems) > 1 and "Senior TypeScript Developer" in systems[1] and "```python" not in systems[1])
check("…and the model was told why", any("declares its stack as 'node-ts'" in s for s in seen), seen[:2])
check("…and the toolchain switched with it: vitest failures are counted",
      any("vitest has failed 2 times" in s for s in seen), seen[-2:])

print("\n== 8. the rest of the ring reads the project, not a Python default ==")
import agents.themis.agent as th  # noqa: E402
check("Themis gate 3 searches .ts/.tsx/.mjs too (contract strings live there on node-ts)",
      all(e in th._GATE3_EXTS for e in (".ts", ".tsx", ".mjs", ".py", ".html")), th._GATE3_EXTS)
settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as ar  # noqa: E402
orig_dp = R.declared_project
R.declared_project = lambda key: {"qa": {"service": "node_demo"}} if key.startswith("ONODE") else {}
try:
    check("Artemis: the project's declared QA folder", ar._service_for("ONODE-2") == "node_demo")
    check("Artemis: the two legacy pilots keep their folders",
          ar._service_for("PLRS-9") == "parking_service" and ar._service_for("SCRUM-3") == "payment_service")
    # not payment_service, and not a guessed `zed_service` either: a guessed folder is one the
    # repo's gates do not run (ONODE-2, evals/test_artemis_ran_it.py)
    try:
        _got = ar._service_for("ZED-1")
    except ValueError as _e:
        _got = f"refused: {_e}"
    check("Artemis: an undeclared project is refused, not guessed", _got.startswith("refused"), _got)
    os.environ["ARTEMIS_SERVICE_ONODE"] = "override_dir"
    check("Artemis: the machine can override", ar._service_for("ONODE-2") == "override_dir")
    os.environ.pop("ARTEMIS_SERVICE_ONODE")
finally:
    R.declared_project = orig_dp
pw = load("Artemis", "playwright")
# the setup starts with npm install; later steps may follow (6 Nov 2026: `npx playwright install
# chromium` for browser specs and screenshots) — this check had pinned the list and went red then
check("Artemis playwright stack: npm install at setup, node_modules hidden, venv kept",
      bool(pw.setup) and pw.setup[0] == "npm install --no-audit --no-fund" and "node_modules/" in pw.local_dirs
      and ".venv/" in pw.local_dirs, pw.setup)
check("…and the browser the specs and screenshots need is installed", "npx playwright install chromium" in pw.setup, pw.setup)
check("Artemis robot-framework stack declares no toolchain (unchanged setup)",
      load("Artemis", "robot-framework").origin == {})
settings.CURRENT_AGENT_NAME = "Hephaestus"

print("\n== 9. Prometheus names files in the repo's own language ==")
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pm  # noqa: E402
orig_ds = R._declared_stacks
R._declared_stacks = lambda key: {"app": "node-ts"} if str(key).startswith("ONODE") else {}
try:
    bad = pm._check_files_to_touch_language({"ticket": "ONODE-2", "files_to_touch": [
        "src/routers/passes.py (new router)", "src/main.py (register)"]})
    check("node-ts contract naming .py files is refused, naming the stack", bad and "'node-ts'" in bad[0]
          and "src/routers/passes.py" in bad[0], bad)
    check("…a .ts plan passes", pm._check_files_to_touch_language(
        {"ticket": "ONODE-2", "files_to_touch": ["src/passes.ts (new)", "src/app.ts"]}) == [])
    check("python-fastapi contracts are judged the same way, in their language",
          pm._check_files_to_touch_language({"ticket": "PLRS-9", "files_to_touch": ["src/routers/x.py"]}) == []
          and pm._check_files_to_touch_language({"ticket": "PLRS-9", "files_to_touch": ["src/x.ts"]}) != [])
    check("schema files (.sql) are never judged as code", pm._check_files_to_touch_language(
        {"ticket": "ONODE-2", "files_to_touch": ["migrations/001.sql"]}) == [])
finally:
    R._declared_stacks = orig_ds
settings.CURRENT_AGENT_NAME = "Hephaestus"

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
