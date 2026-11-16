# -*- coding: utf-8 -*-
"""A developer who finds the contract and the delivered tests saying opposite things can say so
(16 Nov 2026, ONODE-69).

The card removed ensureSchema() and the migrations/ folder. Six delivered test files on origin/main
read exactly those, and the same contract said every delivered test passes unedited. Hephaestus
kept the old code — correctly: a delivered test is the spec — wrote the conflict into his summary,
and the Definition of Done refused his task_complete three times. The round FAILED with a half-done
PR and nobody holding the question.

What this proves, with no LLM and no network:
  1. a contract can declare the delivered tests it rewrites (`modifies.unit_tests`), and a path
     that is not a delivered test file is refused at the designer's save
  2. which test files a failing run shows red is read off the run (a passed file is not evidence)
  3. report_contract_gap: every claim is opened — ids of the contract, files on origin/main that a
     run of this round showed red and that the contract does not already declare
  4. the real loop: ONODE-69's round ends on the gap — and still fails without one
  5. the chain: the gap is ONE design revision for the contract's author; a second is a person's
  6. the next round: a declared test is the developer's to rewrite, and he is told so

Run: python evals/test_contract_gap.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="gap_eval_ckpt_")
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="gap_eval_chain_")
os.environ["LESSONS_DIR"] = tempfile.mkdtemp(prefix="gap_eval_lessons_")
os.environ["HEPHAESTUS_STACK"] = "node-ts"
os.environ["OLYMPUS_TDD"] = "off"
os.environ["OLYMPUS_OBLIGATIONS"] = "off"
os.environ["OLYMPUS_POLICY_COMPLETION_MUTANTS_KILLED"] = "off"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:900])


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


import core.amend_scope as am  # noqa: E402
import core.contract_gap as cg  # noqa: E402

AUDIT = "tests/zzg-31-audit.test.ts"
MIGR = "tests/migration.passes-txn-id.test.ts"


def is_test(p):
    return p.endswith((".test.ts", ".spec.ts")) or p.startswith("tests/")


print("== 1. the contract declares the delivered tests it rewrites ==")
C = {"ticket": "ZZG-69", "modifies": {"unit_tests": {
    AUDIT: "reads the outcome constraint from db/changelog/cards/ZZG-31.sql instead of src/server.ts"}}}
check("modifies.unit_tests is a known key with a shape of its own", am.problems(C, "ZZG-69") == [], am.problems(C, "ZZG-69"))
check("…read back as {path: what it asserts afterwards}", list(cg.unit_tests_declared(C)) == [AUDIT])
bad = {"ticket": "ZZG-69", "modifies": {"unit_tests": [AUDIT]}}
check("a list is refused, with the shape to use", any("must be an object" in e for e in am.problems(bad, "ZZG-69")))
bad = {"ticket": "ZZG-69", "modifies": {"unit_tests": {"D:/ws/app/" + AUDIT: "re-pointed at the changelog file"}}}
check("an absolute path is refused", any("relative to the project repo" in e for e in am.problems(bad, "ZZG-69")))
bad = {"ticket": "ZZG-69", "modifies": {"unit_tests": {AUDIT: "fix"}}}
check("a declaration that does not say what the test asserts afterwards is refused",
      any("must say what that test asserts" in e for e in am.problems(bad, "ZZG-69")))
check("an unknown key of modifies is still refused, naming the three that exist",
      any("'cases', 'cards' and 'unit_tests'" in e for e in am.problems({"modifies": {"tests": {}}}, "ZZG-69")))
on = {AUDIT: True, MIGR: True}
check("a declared file that is a delivered test passes the designer's save",
      cg.declared_problems(C, lambda p: on.get(p, False), is_test) == [])
typo = {"modifies": {"unit_tests": {"tests/zzg-31-audit.tests.ts": "reads the constraint from the changelog file"}}}
errs = cg.declared_problems(typo, lambda p: on.get(p, False), is_test)
check("a path that is not on origin/main is refused (a typo would let the developer change nothing)",
      len(errs) == 1 and "not on origin/main" in errs[0], errs)
src = {"modifies": {"unit_tests": {"src/server.ts": "no longer creates the tables at boot"}}}
check("a source file is refused: it needs no declaration",
      "not a test file" in cg.declared_problems(src, lambda p: True, is_test)[0])
check("git that cannot answer is not read as 'not there'", cg.declared_problems(C, lambda p: None, is_test) == [])
b = cg.brief(C)
check("the developer's brief names the file, what it becomes, and that every OTHER delivered test stays",
      AUDIT in b and "db/changelog/cards/ZZG-31.sql" in b and "Every OTHER delivered test" in b
      and "report_contract_gap" in b, b)
check("no declaration, no brief", cg.brief({"ticket": "ZZG-69"}) == "")

print("\n== 2. which test files a run showed red ==")
VITEST = (
    "❌ Command Failed (Exit Code 1):\n"
    " \x1b[32m✓\x1b[39m tests/quote.test.ts (12 tests) 8ms\n"
    " \x1b[31m❯\x1b[39m tests/zzg-31-audit.test.ts (9 tests | 5 failed) 31ms\n"
    " FAIL  tests/zzg-31-audit.test.ts > source > [B6] server.ts drops the old outcome constraint\n"
    "AssertionError: expected 'import …' to contain 'DROP CONSTRAINT IF EXISTS'\n"
    " ❯ tests/zzg-31-audit.test.ts:41:18\n"
    " FAIL  tests/migration.passes-txn-id.test.ts [ tests/migration.passes-txn-id.test.ts ]\n"
    "Error: ENOENT: no such file or directory, open 'D:\\ws\\app\\migrations\\0002_passes_txn_id_check.sql'\n"
    " ❯ src/server.ts:12:3\n"
    " Test Files  2 failed | 80 passed (82)\n")
red = cg.red_test_files(VITEST, is_test, "D:\\ws\\app")
check("the failed files are read — one failed in its tests, one could not even be imported",
      red == [AUDIT, MIGR], red)
check("…a file the same run PASSED is not evidence, nor is a source file in a stack trace",
      "tests/quote.test.ts" not in red and "src/server.ts" not in red)
PYTEST = ("❌ Command Failed (Exit Code 1):\nFAILED tests/test_boot.py::test_schema_text - AssertionError\n"
          "ERROR tests/test_migrations.py - FileNotFoundError: migrations/0002.sql\ntests/test_ok.py ....\n")
check("pytest's FAILED/ERROR lines read the same way",
      cg.red_test_files(PYTEST, lambda p: p.startswith("tests/"), "") == ["tests/test_boot.py", "tests/test_migrations.py"])
ABS = " FAIL  D:/ws/app/tests/zzg-31-audit.test.ts > x\n"
check("an absolute path inside the workspace is the repo's relative path", cg.red_test_files(ABS, is_test, "D:\\ws\\app") == [AUDIT])
PIPED = ("✅ Command Success:\n"          # `npx vitest run 2>&1 | grep FAIL | head` — the exit code is head's
         " FAIL  tests/migration.passes-txn-id.test.ts [ tests/migration.passes-txn-id.test.ts ]\n"
         "Error: ENOENT: no such file or directory, open 'D:\\ws\\app\\migrations\\0002_passes_txn_id_check.sql'\n"
         " Test Files  4 failed | 39 passed (43)\n")
check("a run piped through grep/tail (exit code 0) still shows its red: the failure LINES are read, not the code",
      cg.red_test_files(PIPED, is_test, "") == [MIGR], cg.red_test_files(PIPED, is_test, ""))
GREEN = ("✅ Command Success:\n ✓ tests/zzg-31-audit.test.ts > audit > returns ERROR when the row FAILED to write\n"
         " ✓ tests/quote.test.ts (12 tests) 8ms\n Test Files  2 passed (2)\n")
check("…and a PASSING line that merely contains the word ERROR or FAILED is not a red file",
      cg.red_test_files(GREEN, is_test, "") == [])
st = {}
cg.remember_red(st, red)
cg.remember_red(st, [AUDIT, "tests/other.test.ts"])
check("red files accumulate across the round's runs without duplicates",
      st["files"] == [AUDIT, MIGR, "tests/other.test.ts"])

print("\n== 3. the evidence of a gap is opened, not believed ==")
IDS = ["B1", "B4", "B7", "W1"]
REASON = ("zzg-31-audit asserts server.ts CONTAINS the DROP CONSTRAINT text B1 says must be gone; "
          "migration.passes-txn-id reads migrations/0002, the folder B4 deletes")


def ev(ids=("B1", "B4"), tests=(AUDIT, MIGR), reason=REASON, declared=None, red_files=(AUDIT, MIGR),
       main=lambda p: on.get(p, False)):
    return cg.evidence_problems(list(ids), list(tests), reason, IDS, declared or {}, main, is_test, list(red_files))


check("ids of the contract + delivered tests a run showed red + a reason = accepted", ev() == [], ev())
check("an id the contract does not have is refused, with the ids it has",
      any("no obligation B9" in e and "B1, B4, B7, W1" in e for e in ev(ids=("B1", "B9"))))
check("no delivered test named is refused: that is not this tool's gap",
      any("`delivered_tests` is required" in e for e in ev(tests=())))
check("a test this round wrote (not on origin/main) is the developer's own draft",
      any("not on origin/main" in e for e in ev(tests=("tests/startup.test.ts",), red_files=("tests/startup.test.ts",))))
e = ev(red_files=(AUDIT,))
check("a delivered test NO run of this round showed red is not evidence — run first",
      len(e) == 1 and MIGR in e[0] and "has not been RED" in e[0] and "red so far: " + AUDIT in e[0], e)
check("a test the contract already declares is the developer's to rewrite, not a gap",
      any("already declared" in x for x in ev(declared={AUDIT: "re-pointed"})))
check("a source file is not a delivered test", any("not a test file" in x for x in ev(tests=("src/server.ts",))))
check("a one-word reason is refused: the author acts on that sentence alone",
      any("`reason` must say" in x for x in ev(reason="conflict")))
check("ids and files may arrive as comma strings", cg.evidence_problems(
    "b1, B4", f"{AUDIT}, {MIGR}", REASON, IDS, {}, lambda p: True, is_test, [AUDIT, MIGR]) == [])
gap = cg.entry("b1, B4", [AUDIT, MIGR], REASON)
line = cg.format_gaps([gap])
check("one machine line per gap: ids | files | reason",
      line.startswith(f"CONTRACT GAP: B1, B4 | {AUDIT}, {MIGR} | zzg-31-audit asserts"), line)
back = cg.parse_gaps("↩️ CONTRACT GAP — nothing delivered\n" + line + "\n\nmy summary")
check("…read back from a round's result", back == [gap], back)
req = cg.revision_request("ZZG-69", back)
check("…and handed to the contract's author with both ways out",
      "obligation(s) B1, B4" in req[0] and AUDIT in req[0] and "modifies" in req[-1] and "unit_tests" in req[-1]
      and "`replace` or `retire`" in req[-1] and "Never leave both standing" in req[-1], req)

print("\n== 4. the real loop: ONODE-69's round ==")
from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
tmp = tempfile.mkdtemp(prefix="gap_loop_")
bare = os.path.join(tmp, "app.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
ws = os.path.join(tmp, "ws")
git(tmp, "clone", "-q", bare, ws)
put(ws, "package.json", '{"name": "app", "type": "module", "scripts": {"test": "vitest run"}}\n')
put(ws, "src/server.ts", "export const ensureSchema = 'DROP CONSTRAINT IF EXISTS x';\n")
put(ws, AUDIT, "it('[B6] server.ts drops the old outcome constraint', () => expect(1).toBe(1));\n")
put(ws, MIGR, "it('reads migrations/0002', () => expect(1).toBe(1));\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "init")
git(ws, "push", "-q", "origin", "main")
git(ws, "checkout", "-q", "-b", "feature/ZZG-69-hephaestus-x")
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)

import agents.hephaestus.agent as ha  # noqa: E402

# the tool runs the stack's whole suite itself; this throwaway repo has no vitest to run. None =
# "could not be run here", so the red files the round's own runs showed stand in (§4c drives it live)
_real_suite_red_now = ha._suite_red_now
ha._suite_red_now = lambda workspace, tc: None
import core.agent_context as ac  # noqa: E402
import core.contract_store as cs  # noqa: E402
import core.guard_runtime as gr  # noqa: E402

CONTRACT = {"ticket": "ZZG-69",
            "business_rules": ["src/server.ts contains no CREATE TABLE, ALTER TABLE or DROP text",
                               "the app issues no schema-changing SQL before listen",
                               "every delivered test passes with no expectation edited",
                               "the migrations/ folder does not exist in the repo"]}
_real_contract = cs.contract_from_git
cs.contract_from_git = lambda key, *a, **k: CONTRACT if str(key).upper() == "ZZG-69" else None
ac.set_issue_key("ZZG-69")
try:
    gr.reset()
    out = ha.report_contract_gap(["B1", "B4"], [AUDIT, MIGR], REASON)
    check("before any run showed them red, the gap is refused and says to run first",
          out.startswith("❌ report_contract_gap refused") and out.count("has not been RED") == 2, out)
    check("…and nothing was recorded", ha._reported_gaps() == [])
    check("the tool is granted by the role, declared with its guardrail, and described to the model",
          "report_contract_gap" in ha.TOOLS and "report_contract_gap(obligation_ids, delivered_tests, reason)" in ha.SYSTEM_PROMPT
          and "report_contract_gap" in ha.TOOL_SCHEMAS)

    ha.run_repo_gates = lambda workspace: {"ok": True, "results": [], "declared": True}
    ha._open_pr_count = lambda workspace, branch: 0
    ha.TOOLS["git_setup_workspace"] = lambda **kw: "✅ Workspace Ready!"
    RUN = {"out": "✅ Command Success:\n Test Files  82 passed (82)\n"}
    ha.TOOLS["run_command"] = lambda command, **kw: RUN["out"]
    script, seen = [], []

    def llm(history, **kw):
        seen.append(str(history[-1].get("content", "")))
        return script.pop(0)
    ha.query_qwen_with_retry = llm
    # what he had done on ONODE-69: the part that CAN be delivered, with a test, committed
    put(ws, "src/startup.ts", "export const startApp = () => 0;\n")
    put(ws, "src/startup.test.ts", "it('[B2] issues no schema SQL before listen', () => expect(0).toBe(0));\n")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "ZZG-69: startup issues no schema SQL")
    TASK = "Implement ZZG-69. Read the design contract via ask_apollo, code it, run the project's tests, commit, push, open a PR."
    setup = '{"action": "git_setup_workspace", "args": {"issue_key": "ZZG-69"}}'
    run = '{"action": "run_command", "args": {"command": "npx vitest run"}}'
    report = ('{"action": "report_contract_gap", "args": {"obligation_ids": ["B1", "B4"], "delivered_tests": ["'
              + AUDIT + '", "' + MIGR + '"], "reason": "' + REASON + '"}}')
    done = '{"action": "task_complete", "args": {"summary": "B1/B4 cannot be met: delivered tests pin the old code."}}'

    RUN["out"] = VITEST
    gr.reset()
    script[:] = [setup, run, report, done]
    seen.clear()
    out = ha.run_hephaestus_task(TASK, job_id="gap_eval_a", max_steps=8)
    check("the round ENDS on the gap: nothing delivered, and the line the chain reads",
          str(out).startswith("↩️ CONTRACT GAP — nothing delivered")
          and f"CONTRACT GAP: B1, B4 | {AUDIT}, {MIGR} | " in str(out), str(out)[:500])
    check("…the run's red files were the evidence (recorded by the loop, not by his word)",
          any("Contract gap recorded: B1, B4 against 2 delivered test file(s)" in s for s in seen), seen[-2:])
    check("…and his own summary rides along", "delivered tests pin the old code" in str(out))

    print("\n== 4b. the evidence is read from the WHOLE run, not the 2,300 characters the model is shown ==")
    # The first live round (ONODE-69 r3): five delivered files red, two inside the slice the model
    # sees. He named all five, the check saw two, the designer declared two, the next round stopped
    # on the other three. A detector must see more than the text it is checking a claim against.
    put(tmp, "vitest_fake.py",
        "import sys\n"
        "print(' FAIL  " + AUDIT + " > source > [B6] server.ts drops the old outcome constraint')\n"
        "print('x' * 4000)\n"
        "print(' FAIL  " + MIGR + " [ " + MIGR + " ]')\n"
        "print('y' * 4000)\n"
        "print(' Test Files  2 failed | 80 passed (82)')\n"
        "sys.exit(1)\n")
    _fake_tool = ha.TOOLS["run_command"]
    ha.TOOLS["run_command"] = ha.run_sandbox_command
    PY = sys.executable.replace("\\", "/")
    FAKE = os.path.join(tmp, "vitest_fake.py").replace("\\", "/")
    real_run = '{"action": "run_command", "args": {"command": "%s %s"}}' % (PY, FAKE)
    try:
        shown = ha.run_sandbox_command("%s %s" % (PY, FAKE))
        check("the model's copy of that run does not contain the second red file (it is cut in the middle)",
              AUDIT in shown and MIGR not in shown and "TRUNCATED" in shown, shown[:300])
        gr.reset()
        script[:] = [setup, real_run, report, done, done, done]
        seen.clear()
        out_full = ha.run_hephaestus_task(TASK, job_id="gap_eval_full", max_steps=14)
        check("…and both files are accepted as red all the same: the loop read the whole output",
              str(out_full).startswith("↩️ CONTRACT GAP — nothing delivered") and MIGR in str(out_full), [s[:300] for s in seen[-3:]])
        one = ('{"action": "report_contract_gap", "args": {"obligation_ids": ["B1"], "delivered_tests": ["'
               + AUDIT + '"], "reason": "' + REASON + '"}}')
        gr.reset()
        script[:] = [setup, real_run, one, done, done, done]
        seen.clear()
        ha.run_hephaestus_task(TASK, job_id="gap_eval_partial", max_steps=14)
        check("a gap that leaves out a delivered file the same round showed red is told so, by name",
              any("1 other delivered test file(s) were red" in s and MIGR in s for s in seen), [s[:400] for s in seen[-2:]])
        print("\n== 4c. a test run piped into a filter keeps the TEST RUN's verdict ==")
        # ONODE-69 r5: every run was `npx vitest run … 2>&1 | tail -N`. The exit code was tail's, so a
        # red suite read "Command Success": the red-first guard never saw a red and refused his source
        # write twelve times, to max_steps; the round before, five gap reports were "not red".
        put(tmp, "tailfilter.py", "import sys\nprint(sys.stdin.read()[-60:])\n")
        TAILF = os.path.join(tmp, "tailfilter.py").replace("\\", "/")
        check("the first real pipe is found — not one inside quotes, not `||`",
              ha._first_pipe('grep "a|b" x || echo none') == -1 and ha._first_pipe("a 2>&1 | tail -5") == 7)
        check("only a TEST run is split from its filter; any other pipeline keeps the last program's answer",
              ha._split_test_pipe("npx vitest run 2>&1 | tail -60", ws) == ("npx vitest run 2>&1", "tail -60")
              and ha._split_test_pipe("grep -rn x src | grep -v y", ws) is None
              and ha._split_test_pipe("cd mobile && npx vitest run | tail -5", ws) is None)
        piped_out = ha.run_sandbox_command("%s %s | %s %s" % (PY, FAKE, PY, TAILF))
        check("a red run piped into a filter is a FAILED command, and says whose exit code that is",
              piped_out.startswith("❌ Command Failed (Exit Code 1)") and "TEST RUN's own" in piped_out, piped_out[:300])
        check("…the model sees what the filter let through (the tail), not the whole run",
              "2 failed | 80 passed" in piped_out and AUDIT not in piped_out, piped_out[:300])
        check("…and code that reads the run has ALL of it: both red files",
              cg.red_test_files(ha._LAST_RUN["output"], is_test, ws) == [AUDIT, MIGR], ha._LAST_RUN["output"][:200])
        import core.toolchain as _tcm  # noqa: E402
        check("so the loop's own question 'did the tests fail?' is answered yes for a piped run",
              _tcm.active(workspace=ws, agent="Hephaestus").parser.failed(piped_out))

        print("\n== 4d. the gap's evidence is a suite run made by the TOOL, and it must be complete ==")
        # Five chain rounds on ONODE-69: each gap named the files one of HIS runs happened to show
        # (2, then 1, then 3) and the designer declares exactly what a gap names.
        LIVE = {"red": [AUDIT, MIGR]}
        ha._suite_red_now = lambda workspace, tc: list(LIVE["red"])
        gr.reset()
        out_l = ha.report_contract_gap(["B1"], [AUDIT], REASON)
        check("a gap that names fewer delivered files than the tool's own run shows red is refused, naming the rest",
              out_l.startswith("❌ report_contract_gap refused") and "1 MORE delivered test file(s)" in out_l
              and MIGR in out_l and "in this one call" in out_l and ha._reported_gaps() == [], out_l)
        out_l = ha.report_contract_gap(["B1", "B4"], [AUDIT, MIGR], REASON)
        check("…naming every one of them is accepted", out_l.startswith("✅ Contract gap recorded: B1, B4 against 2"), out_l)
        LIVE["red"] = []
        gr.reset()
        out_l = ha.report_contract_gap(["B1", "B4"], [AUDIT, MIGR], REASON)
        check("a tree put back before reporting has nothing red: refused, told to leave the change in place",
              out_l.count("is not RED right now") == 2 and "IN PLACE" in out_l and "nothing is red right now" in out_l, out_l)
        LIVE["red"] = [AUDIT, MIGR, "src/startup.test.ts"]       # his own new test, not on origin/main
        out_l = ha.report_contract_gap(["B1", "B4"], [AUDIT, MIGR], REASON)
        check("a red test of his OWN (not on origin/main) is not something the gap must name",
              out_l.startswith("✅ Contract gap recorded"), out_l)
        check("the suite is the stack's own test command, run by the tool (no LLM, no agent run needed)",
              _real_suite_red_now(ws, None) is None and "tc.test" in open(ha.__file__, encoding="utf-8").read()
              and "LEAVE IT IN PLACE" in ha.SYSTEM_PROMPT)
    finally:
        ha._suite_red_now = lambda workspace, tc: None
        ha.TOOLS["run_command"] = _fake_tool
        os.remove(os.path.join(tmp, "vitest_fake.py"))

    print("\n== 5. the chain ==")
    import a2a.choreography as ch  # noqa: E402
    import core.tools.jira_ops as jo  # noqa: E402
    NOTES = []
    _orig_comment = jo.add_issue_comment
    jo.add_issue_comment = lambda key, body: NOTES.append((key, body)) or True
    ch._DEV_CONTRACT_GAPS.clear()
    evs = ch._contract_gap_events("ZZG-69", str(out))
    check("a reported gap → ONE design.requested for the contract's author, the gap and both ways out as its gaps",
          isinstance(evs, list) and len(evs) == 1 and evs[0]["type"] == "design.requested"
          and "CONTRACT GAP reported by the developer of ZZG-69" in evs[0]["payload"]["gaps"][0]
          and "unit_tests" in evs[0]["payload"]["gaps"][-1]
          and evs[0]["payload"]["requested_by"] == "the developer (report_contract_gap)", evs)
    check("no gap in the result → None, the caller goes on as it always did",
          ch._contract_gap_events("ZZG-69", "✅ PR opened, 3 tests added") is None)
    evs2 = ch._contract_gap_events("ZZG-69", str(out))
    check("the SAME card's developer blocked again after the revision → no event, the card says a person decides",
          evs2 == [] and NOTES and NOTES[-1][0] == "ZZG-69" and "a person" in NOTES[-1][1] and AUDIT in NOTES[-1][1],
          (evs2, NOTES))
    srcc = open(os.path.join(ROOT, "a2a", "choreography.py"), encoding="utf-8").read()
    check("both developer rounds (the first, the gate-3 revision) read the gap before anything else",
          srcc.count("gap = _contract_gap_events(key, res)") == 2)
    jo.add_issue_comment = _orig_comment

    print("\n== 5b. the revision the gap asked for must ANSWER it ==")
    # ONODE-69 r4: the designer's first patch declared the test files and re-worded a rule; an
    # unrelated structure check refused it; his second patch carried only that fix, passed every
    # gate and was published without the declaration. The developer hit the same files again.
    waiting = cg.pending("ZZG-69")
    check("the chain kept the gap the revision was requested for, with the obligations as they read then",
          len(waiting) == 1 and waiting[0]["tests"] == [AUDIT, MIGR]
          and waiting[0]["texts"]["B1"].startswith("src/server.ts contains no CREATE TABLE"), waiting)
    from core.test_obligations import obligations as _obl  # noqa: E402

    def texts(c):
        return {o.id: o.text for o in _obl(c)}
    same = dict(CONTRACT, business_rules=CONTRACT["business_rules"][:2] + ["every delivered test still passes"]
                + CONTRACT["business_rules"][3:])
    errs = cg.unanswered(waiting, same, texts(same))
    check("a revision that re-words ANOTHER rule and declares nothing does not answer it — files and ids named",
          len(errs) == 1 and AUDIT in errs[0] and MIGR in errs[0] and "B1, B4 still read" in errs[0]
          and '"unit_tests"' in errs[0] and "applied NOTHING" in errs[0], errs)
    half = dict(CONTRACT, modifies={"unit_tests": {AUDIT: "reads the constraint from the changelog card file"}})
    errs = cg.unanswered(waiting, half, texts(half))
    check("declaring SOME of the named files leaves the rest open, by name",
          len(errs) == 1 and MIGR in errs[0] and AUDIT + '"' not in errs[0], errs)
    full = dict(CONTRACT, modifies={"unit_tests": {AUDIT: "reads the constraint from the changelog card file",
                                                   MIGR: "reads db/changelog/cards/ZZG-23.sql instead"}})
    check("declaring every named file answers it", cg.unanswered(waiting, full, texts(full)) == [])
    reworded = dict(CONTRACT, business_rules=["server.ts keeps ensureSchema but never calls it"] + CONTRACT["business_rules"][1:3]
                    + ["the migrations/ folder stays until its tests are re-pointed by a later card"])
    check("…and so does re-wording every obligation the gap names (the other way out)",
          cg.unanswered(waiting, reworded, texts(reworded)) == [])
    import agents.prometheus.agent as pa  # noqa: E402
    check("the designer's save runs it as a registered gate, under the project's policy",
          len(pa._check_answers_developer_gap(same)) == 1 and pa._check_answers_developer_gap(full) == []
          and '_policy_gate("revision.answers_developer_gap"' in open(pa.__file__, encoding="utf-8").read())
    import core.tools.apollo_client as apc  # noqa: E402
    _real_gdc, _real_save = apc.get_design_contract, pa.save_design_contract
    apc.get_design_contract = lambda key: dict(CONTRACT)
    pa.save_design_contract = lambda filename, content: ("❌ Contract REJECTED — 1 problem(s) across 1 check(s). The contract "
                                                          "was NOT saved. Fix EVERY section below in ONE rewrite, then call "
                                                          "save_design_contract again.\n── Contract structure ──\n  - x")
    try:
        out_r = pa.revise_design_contract({"ticket": "ZZG-69", "set": {"modifies": {"unit_tests": {AUDIT: "re-pointed at the changelog"}}},
                                           "replace": {"B3": "every delivered test not named in modifies.unit_tests passes unedited"}})
    finally:
        apc.get_design_contract, pa.save_design_contract = _real_gdc, _real_save
    check("a refused PATCH says nothing of it was applied and to resend ALL of it — with revise, not save",
          out_r.startswith("🩹 NOTHING of this patch was applied") and "set, replace" in out_r
          and "then call revise_design_contract again" in out_r and "save_design_contract again" not in out_r, out_r[:500])
    check("a developer round that ends WITHOUT a gap clears what was waiting",
          ch._contract_gap_events("ZZG-69", "✅ PR opened") is None and cg.pending("ZZG-69") == [])

    print("\n== 6. the next round: the contract declares the tests ==")
    DECLARED = dict(CONTRACT, modifies={"unit_tests": {
        AUDIT: "reads the outcome constraint from db/changelog/cards/ZZG-31.sql instead of src/server.ts",
        MIGR: "reads db/changelog/cards/ZZG-23.sql instead of migrations/0002"}})
    cs.contract_from_git = lambda key, *a, **k: DECLARED if str(key).upper() == "ZZG-69" else None
    gr.reset()
    script[:] = [setup, run, report, done, done, done, done]
    seen.clear()
    out = ha.run_hephaestus_task(TASK, job_id="gap_eval_b", max_steps=8)
    check("his first message names the delivered tests the contract now lets him rewrite",
          "DELIVERED TESTS THIS CARD REWRITES" in seen[0] and AUDIT in seen[0] and "ZZG-23.sql" in seen[0], seen[0][-700:])
    check("…and a gap over a test the contract already declares is refused: it is his to rewrite",
          any("report_contract_gap refused" in s and s.count("already declared") == 2 for s in seen), seen[3][:400] if len(seen) > 3 else seen)
    check("…so the round does not end on a gap", "CONTRACT GAP — nothing delivered" not in str(out), str(out)[:300])
    check("the declared files are not 'pinned' for the escalation hint", set(ha._declared_unit_tests()) == {AUDIT, MIGR})
finally:
    cs.contract_from_git = _real_contract

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
