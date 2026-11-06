"""Guardrail hooks — the guards that sit on the tool boundary, moved out of the agent loops
(2 Nov 2026). Each function is a hook of one guardrail in core/guardrails.py and runs only when
the agent's role file declares that guardrail (core/guard_runtime.run_tool). The bodies are the
old inline code, unchanged in behaviour; the loop-local variables they used became ctx.state.
"""
import logging
import re

from core.guard_runtime import Block, Note, Rewrite

logger = logging.getLogger("GuardHooks")


# ─────────────────────────────────────────────────────────── runtime.role_tools (every agent)
def role_tools_before(ctx):
    """The role file decides what this agent may call (was: first lines of execute_tool_dynamic)."""
    from core.roles import refuse_undeclared_tool
    refusal = refuse_undeclared_tool(ctx.agent, ctx.action)
    return Block(refusal) if refusal else None


# ─────────────────────────────────────────────────────────── completion.tests_must_pass (Artemis)
_PUBLISH = ("git_commit", "git_push", "create_pr")
_TEST_FILE = re.compile(r"\.robot$|\.(spec|test)\.(ts|tsx|js|mjs|cjs)$", re.IGNORECASE)
_SPEC_FILE = re.compile(r"\.(spec|test)\.(ts|tsx|js|mjs|cjs)$", re.IGNORECASE)


def tests_must_pass_before(ctx):
    """🛑 TESTS-MUST-PASS GATE — enforce "FIX ON FAIL: DO NOT COMMIT" in CODE, not just the prompt
    (the LLM broke it — after unfixable failures it opened a PR with a red suite). Every publish
    action is blocked until the LATEST run of the stack's test runner reported a pass."""
    if ctx.action not in _PUBLISH or ctx.state.get("passed"):
        return None
    logger.warning(f"⛔ TESTS-MUST-PASS GATE — blocked {ctx.action} (no passing test run yet)")
    print(f"⛔ TESTS-MUST-PASS GATE tripped — blocking {ctx.action}")
    return Block(
        f"❌ BLOCKED: '{ctx.action}' is not allowed — the tests have NOT passed yet. "
        f"Rule: FIX ON FAIL, DO NOT COMMIT.\n"
        f"→ If the test/setup is fixable: fix it and re-run your stack's test runner "
        f"(run_robot_test → '✅ Tests Passed', or run_project_checks → 'Repo gates: "
        f"PASSED') until it passes, THEN commit.\n"
        f"→ If the failure is ENVIRONMENTAL and outside your control (e.g. "
        f"'resources/config.robot' or a shared keyword is missing, a dependency isn't "
        f"installed), STOP: call task_complete reporting BLOCKED with the exact error. "
        f"NEVER open a PR with a failing suite.")


def perf_budget_before(ctx):
    """completion.perf_budget — a card whose contract declares performance budgets is not
    published until a k6 run of a script carrying every budget has passed in this round."""
    if ctx.action not in _PUBLISH or ctx.state.get("perf_passed"):
        return None
    from core import perf_budget as pb
    from core.agent_context import get_issue_key
    key = (get_issue_key() or "").upper()
    if not key:
        return None
    try:
        from core.tools.apollo_client import get_design_contract
        rows = pb.budgets(get_design_contract(key))
    except Exception:  # noqa: BLE001 — no contract readable = nothing to hold the card to
        return None
    if not rows:
        return None
    print(f"⛔ PERF BUDGET GATE — blocked {ctx.action} ({len(rows)} budget(s) unproven)")
    return Block(f"❌ BLOCKED: '{ctx.action}' — {key}'s contract declares {len(rows)} performance "
                 f"budget(s) and no k6 run has passed this round. Write the k6 script with the "
                 f"budgets verbatim and run_k6 it until '⚡ k6 PASSED'. A budget the system cannot "
                 f"meet is a finding: report it via task_complete — never loosen a threshold.")


def perf_budget_after(ctx):
    """run_k6 PASSED flips the gate; rewriting a k6 script flips it back (unverified again)."""
    out = str((ctx.result or {}).get("output", ""))
    if ctx.action == "run_k6":
        ctx.state["perf_passed"] = out.lstrip().startswith("⚡ k6 PASSED")
    elif ctx.action in ("write_file", "append_file") and str(ctx.args.get("file_path", "")).endswith(".k6.js"):
        ctx.state["perf_passed"] = False
    return None


def tests_must_pass_after(ctx):
    """A pass flips the gate on; rewriting a suite file flips it off (unverified until re-run)."""
    out = str((ctx.result or {}).get("output", ""))
    if ctx.action == "run_robot_test":
        ctx.state["passed"] = "✅ Tests Passed" in out
    elif ctx.action == "run_project_checks":
        # a stack whose runner is the repo's declared gates (Playwright: npx playwright test)
        passed = out.lstrip().startswith("Repo gates: PASSED")
        # ...and the run must have COLLECTED what this round wrote: ONODE-2's 18 specs sat
        # outside the config's testDir, the gate ran health.spec alone and said PASSED
        missing = [f for f in ctx.state.get("written", [])
                   if _SPEC_FILE.search(f) and f.replace("\\", "/").rsplit("/", 1)[-1] not in out]
        ctx.state["passed"] = passed and not missing
        if passed and missing:
            return Note(f"⚠️ NOT A PASS FOR YOUR WORK: the gates passed, but their output never "
                        f"mentions {missing} — the run did not collect the spec(s) you wrote. A "
                        f"spec outside the config's testDir is never executed. Move it under the "
                        f"folder the gate's config covers, then run_project_checks again.")
    elif ctx.action in ("write_file", "append_file") and _TEST_FILE.search(str(ctx.args.get("file_path", ""))):
        ctx.state["passed"] = False
        path = str(ctx.args.get("file_path", ""))
        if path not in ctx.state.setdefault("written", []):
            ctx.state["written"].append(path)
    return None


# ─────────────────────────────────────────────────────────── tool.no_csv_no_improvise (Artemis)
def no_csv_after(ctx):
    """🚫 NO-CSV GUARD — the test-design CSV is the ONLY source of test cases. If it is missing,
    Artemis MUST NOT improvise a design from the Jira ticket (that hallucinates the schema — e.g.
    guessing table `users` when it is `owners`). read_file's bland error becomes a hard BLOCK
    directive. Matches read_file's EXACT sentinel ("File not found at"): a successfully-read CSV
    legitimately contains "not found" (a 404 case's "Lot not found" detail)."""
    fp = str(ctx.args.get("file_path", "")).replace("\\", "/")
    result = str((ctx.result or {}).get("output", ""))
    if not (ctx.action == "read_file" and "test_designs" in fp and fp.endswith(".csv")
            and "File not found at" in result):
        return None
    # RETRY-SYNC before blocking: the CSV PR can merge after the workspace synced (a race that
    # hit Artemis twice in PLRS-18/19) → pull once and read again
    try:
        from core.config import settings
        from core.tools.file_ops import read_file
        from core.tools.git_ops import run_git_cmd
        run_git_cmd("git pull", cwd=settings.AGENT_WORKSPACE)
        retry = read_file(ctx.args.get("file_path"))
        if "File not found at" not in str(retry):
            logger.info("🔁 NO-CSV retry-pull succeeded — CSV found after pull.")
            return Rewrite("ℹ️ CSV appeared after a git pull (it was merged moments "
                           "after your workspace synced).\n" + str(retry))
    except Exception:  # noqa: BLE001
        pass
    logger.warning("⛔ NO-CSV GUARD tripped — instructing Artemis to STOP (no improvising).")
    path = ctx.args.get("file_path")
    return Rewrite(
        f"❌ TEST DESIGN CSV NOT FOUND at {path}. This is a BLOCKER, "
        f"NOT a cue to improvise.\n"
        f"You MUST NOT derive, guess, or reconstruct test cases from the Jira ticket — the "
        f"CSV is the ONLY source of test cases (Athena owns test design; the ticket is "
        f"reference only). Improvising here produces wrong tests (e.g. guessing table "
        f"`users` when the schema is `owners`).\n"
        f"➡️ Call task_complete NOW with: {{\"action\": \"task_complete\", \"args\": "
        f"{{\"summary\": \"BLOCKED: no test design CSV at {path} — Athena "
        f"must publish it (merge the test-design PR) before Artemis can run.\"}}}}")


# ─────────────────────────────────────────────────────────── loop.lookup_cap (Artemis)
# every Artemis tool that only LOOKS — a streak of these with no write is the PLRS-103 /
# ONODE-24 shape, whatever the tool's name
READ_ONLY_TOOLS = ("read_file", "list_files", "search_robot_syntax", "get_jira_issue")


def lookup_cap_before(ctx):
    """LOOKING THINGS UP IS NOT PROGRESS. PLRS-103's run spent 48 of its 50 steps on
    search_robot_syntax and never wrote one line; ONODE-24's (6 Nov 2026, the first [WEB]
    Playwright card) spent 46 of 50 on read_file — every existing spec and every mobile flow —
    and this cap, which counted only syntax lookups, never spoke. Reading is only ever a means to
    writing: past ARTEMIS_MAX_LOOKUPS syntax lookups (6) OR ARTEMIS_MAX_READS read-only calls of
    any kind (12) in a row with no write, the call is refused with a push to write."""
    import os
    limit = int(os.getenv("ARTEMIS_MAX_LOOKUPS", "6"))
    read_limit = int(os.getenv("ARTEMIS_MAX_READS", "12"))
    if ctx.action not in READ_ONLY_TOOLS:
        ctx.state["n"] = 0
        ctx.state["reads"] = 0
        return None
    ctx.state["reads"] = ctx.state.get("reads", 0) + 1
    if ctx.action == "search_robot_syntax":
        ctx.state["n"] = ctx.state.get("n", 0) + 1
    n, reads = ctx.state.get("n", 0), ctx.state["reads"]
    if n <= limit and reads <= read_limit:
        return None
    ctx.state["n"], ctx.state["reads"] = 0, 0
    left = max(0, int(ctx.info.get("max_steps", 0)) - int(ctx.info.get("step", 0)))
    what = f"{n} syntax lookups" if n > limit else f"{reads} read-only calls ({ctx.action} was the last)"
    print(f"⛔ {what}, no write — pushing to write")
    return Block(
        f"⛔ {what} in a row and not one line written. Stop reading — you have the CSV, the "
        f"project's config and fixtures and an example in your instructions; nothing another "
        f"file could tell you is worth a turn now. Write the suite NOW with what you have: a "
        f"first batch of 6-8 cases via write_file, then append_file for the rest, then run it. "
        f"A run that fails tells you more than another read, and you have {left} step(s) left.")


# ─────────────────────────────────────────────────────────── loop.repeat_call (Athena)
def _repeat_guard(ctx):
    from core.progress import RepeatedCallGuard
    return RepeatedCallGuard.from_state(ctx.state.get("guard") or {})


def repeat_call_before(ctx):
    """A call already known to return the same answer is not worth a step: SCRUM-37 spent 14 of
    25 on git_pull answering "Nothing to pull … not an error to retry" every single time. Skip the
    execution and hand back the directive instead."""
    g = _repeat_guard(ctx)
    if not g.would_repeat(ctx.action, ctx.args):
        return None
    message = g.skip_message(ctx.action, ctx.args)
    ctx.state["guard"] = g.to_state()
    print(f"🔁 Skipped repeat call: {ctx.action}")
    return Block(message)


def repeat_call_after(ctx):
    g = _repeat_guard(ctx)
    note = g.record(ctx.action, ctx.args, (ctx.result or {}).get("output", ""))
    ctx.state["guard"] = g.to_state()
    if note:
        print(f"🔁 Repeat detected on {ctx.action} — directive attached")
        return Note(note)
    return None


# ─────────────────────────────────────────────────────────── completion.tdd_red_first (Hephaestus)
_CODE_WRITES = ("write_file", "append_file", "edit_file", "replace_function", "move_functions")


def _tdd_paths(ctx):
    a = ctx.args or {}
    return [str(p).replace("\\", "/") for p in (a.get("file_path"), a.get("target_file")) if p]


def _branch_has_test_changes(tc) -> bool:
    """A resumed branch already carries this card's tests (an earlier round wrote them)."""
    from core.config import settings
    from core.tools.git_ops import run_git_cmd
    ws = settings.AGENT_WORKSPACE
    changed = (str(run_git_cmd("git diff --name-only origin/main", cwd=ws, check=False) or "")
               + "\n" + str(run_git_cmd("git ls-files --others --exclude-standard", cwd=ws,
                                         check=False) or ""))
    return any(tc.classify(p.strip()) == "test" for p in changed.splitlines() if p.strip())


def tdd_red_first_before(ctx):
    """RED FIRST, in code. The prompt has said "TDD" since the start and ONODE-2 did it by
    choice (test → red → source → green) — but a round that wrote the source first passed every
    check just the same. Now a write to a source CODE file is refused until a test run has
    FAILED in this round while the branch carries test changes: the test that states the
    behaviour exists and was seen to fail. A test that fails because the module does not exist
    yet counts — that is the classic first red."""
    if ctx.action not in _CODE_WRITES or ctx.state.get("red"):
        return None
    from core.toolchain import active
    tc = active(agent=ctx.agent)
    if tc is None or not tc.code_exts:
        return None
    src = [p for p in _tdd_paths(ctx)
           if tc.classify(p) == "source" and p.endswith(tuple(tc.code_exts))]
    if not src:
        return None
    from core.agent_context import get_issue_key
    from core.test_obligations import policy
    mode = policy(get_issue_key(), "tdd")
    if mode == "off":
        return None
    msg = (f"❌ TDD — RED FIRST: you are writing source `{src[0]}`, but no test has FAILED yet in "
           f"this round. Write (or extend) the test that states this behaviour — the contract's "
           f"worked examples / errors / edge cases, tagged with their ids — run `{tc.test or tc.runner}`, "
           f"see it FAIL, then write the source. A test failing because the module does not exist "
           f"yet counts as red.")
    if mode == "advisory":
        if not ctx.state.get("advised"):
            ctx.state["advised"] = True
            print("⚠️ TDD (advisory): source written before a red test run")
            ctx.state["note"] = msg.replace("❌ TDD", "⚠️ TDD (advisory, not blocking)")
        return None
    print(f"⛔ TDD red-first — blocked {ctx.action} {src[0]}")
    return Block(msg)


def tdd_red_first_after(ctx):
    """Remember test writes; a FAILED run of the stack's test command after one is the red."""
    note = ctx.state.pop("note", None)
    from core.toolchain import active
    tc = active(agent=ctx.agent)
    if tc is None:
        return Note(note) if note else None
    if ctx.action in _CODE_WRITES and any(tc.classify(p) == "test" for p in _tdd_paths(ctx)):
        if (ctx.result or {}).get("success", True):
            ctx.state["test_written"] = True
    elif ctx.action == "run_command" and tc.is_test_command(str((ctx.args or {}).get("command", ""))):
        out = str((ctx.result or {}).get("output", ""))
        red = tc.parser.failed(out) or tc.parser.summary_failed(out)
        if red and not ctx.state.get("red") and (ctx.state.get("test_written") or _branch_has_test_changes(tc)):
            ctx.state["red"] = True
            print("🔴 TDD: red observed — source writes are open")
    return Note(note) if note else None



# ───────────────────────────────────────────────────────────── tool.spec_fidelity (Artemis, playwright)
def _spec_problems(path: str) -> list:
    import os
    from core.config import settings
    from agents.artemis.agent import _check_spec_fidelity
    ws = settings.AGENT_WORKSPACE
    full = path if os.path.isabs(path) else os.path.join(ws, path)
    return _check_spec_fidelity(full, ws) if os.path.isfile(full) else []


def _fidelity_report(problems: list) -> str:
    shown = "\n".join(f"  - {p}" for p in problems[:15])
    more = f"\n  … and {len(problems) - 15} more" if len(problems) > 15 else ""
    return (f"{shown}{more}\n👉 Every CSV row becomes a test that does what the row says: its "
            f"PreRequisites SQL through `db.exec`, its Post-Assertions through `db.value`/`db.rows`, "
            f"its `Mock …` through `mock.arm(...)`, its Teardown through `db.exec` (the fixtures "
            f"come from resources/playwright/fixtures.ts). If the app is what disagrees, the test "
            f"stays red and that is the finding — never move the expectation.")


# ─────────────────────────────────────────────────────────── tool.flow_fidelity (Artemis, maestro)
_FLOW_FILE = re.compile(r"(^|[\\/])tests[\\/][^\\/]+[\\/]([A-Za-z][A-Za-z0-9]*-\d+)[\\/][^\\/]+\.ya?ml$")


def _flow_dir_problems(rel_dir: str) -> list:
    import os
    from core.config import settings
    from agents.artemis.agent import _check_flow_fidelity
    ws = settings.AGENT_WORKSPACE
    full = rel_dir if os.path.isabs(rel_dir) else os.path.join(ws, rel_dir)
    return _check_flow_fidelity(full, ws)


def _branch_flow_dirs() -> list:
    """Every flow folder of THIS card the branch carries against origin/main (fail-open)."""
    try:
        from core.agent_context import get_issue_key
        key = (get_issue_key() or "").strip().upper()
        if not key:
            return []
        from core.config import settings
        from core.tools.git_ops import run_git_cmd
        ws = settings.AGENT_WORKSPACE
        out = str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=ws, check=False) or "")
        out += "\n" + str(run_git_cmd("git status --porcelain --untracked-files=all", cwd=ws,
                                       check=False) or "")
        dirs = []
        for line in out.splitlines():
            p = line.strip().split()[-1] if line.strip() else ""
            m = _FLOW_FILE.search(p)
            if m and m.group(2).upper() == key:
                d = p.replace("\\", "/").rsplit("/", 1)[0]
                if d not in dirs:
                    dirs.append(d)
        return dirs
    except Exception:  # noqa: BLE001
        return []


def flow_fidelity_after(ctx):
    """A flow just written: the card's whole flow folder is compared with its CSV at once."""
    path = str((ctx.args or {}).get("file_path", "")).replace("\\", "/")
    if ctx.action not in ("write_file", "append_file") or not _FLOW_FILE.search(path):
        return None
    d = path.rsplit("/", 1)[0]
    if d not in ctx.state.setdefault("flow_dirs", []):
        ctx.state["flow_dirs"].append(d)
    problems = _flow_dir_problems(d)
    if problems:
        return Note(f"⚠️ The flows do not yet automate every CSV row faithfully ({len(problems)}):\n"
                    + _flow_report(problems))
    return None


def flow_fidelity_before(ctx):
    """Publishing is refused while the card's flows disagree with its CSV."""
    if ctx.action not in _PUBLISH:
        return None
    dirs = list(dict.fromkeys(list(ctx.state.get("flow_dirs", [])) + _branch_flow_dirs()))
    problems = [p for d in dirs for p in _flow_dir_problems(d)]
    if not problems:
        return None
    print(f"⛔ FLOW FIDELITY — blocked {ctx.action} ({len(problems)} problem(s))")
    return Block(f"❌ BLOCKED: '{ctx.action}' — the Maestro flows do not do what the CSV says "
                 f"({len(problems)}):\n" + _flow_report(problems))


def _flow_report(problems: list) -> str:
    shown = "\n".join(f"  - {p}" for p in problems[:15])
    more = f"\n  … and {len(problems) - 15} more" if len(problems) > 15 else ""
    return (f"{shown}{more}\n👉 One flow per CSV row, named <CaseID>.yaml, launching the app with "
            f"clearState and asserting every text the row's `Screen shows [...]` names with "
            f"assertVisible, verbatim. If the app is what disagrees, the flow stays red and that is "
            f"the finding — never move the expectation.")


def _branch_specs() -> list:
    """Every spec this branch carries against origin/main — not only the ones written this round.

    ONODE-12: Artemis resumed a branch whose spec predated the corrected CSV, merged main in, never
    rewrote the spec, and pushed. The gate only knew specs written THIS round, so it checked
    nothing and a stale assertion shipped green. Fail-open: no git, no list."""
    try:
        from core.agent_context import get_issue_key
        key = (get_issue_key() or "").strip().upper()
        if not key:
            return []    # no card in context — nothing to scope to
        from core.config import settings
        from core.tools.git_ops import run_git_cmd
        ws = settings.AGENT_WORKSPACE
        out = str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=ws, check=False) or "")
        out += "\n" + str(run_git_cmd("git diff --name-only HEAD", cwd=ws, check=False) or "")
        # only THIS card's specs (named after it) — another card's file is its own round's business
        return [p.strip() for p in out.splitlines()
                if p.strip() and _SPEC_FILE.search(p.strip()) and key in p.strip().upper()]
    except Exception:
        return []


def spec_fidelity_after(ctx):
    """A spec just written is compared with its CSV row by row; the agent hears it at once."""
    path = str((ctx.args or {}).get("file_path", ""))
    if ctx.action not in ("write_file", "append_file") or not _SPEC_FILE.search(path):
        return None
    if path not in ctx.state.setdefault("specs", []):
        ctx.state["specs"].append(path)
    problems = _spec_problems(path)
    if problems:
        return Note(f"⚠️ This spec does not automate its CSV rows faithfully ({len(problems)}):\n"
                    + _fidelity_report(problems))
    return None


def spec_fidelity_before(ctx):
    """Publishing is refused while any spec this round wrote still disagrees with its CSV."""
    if ctx.action not in _PUBLISH:
        return None
    specs = list(dict.fromkeys(list(ctx.state.get("specs", [])) + _branch_specs()))
    problems = [p for s in specs for p in _spec_problems(s)]
    if not problems:
        return None
    print(f"⛔ SPEC FIDELITY — blocked {ctx.action} ({len(problems)} problem(s))")
    return Block(f"❌ BLOCKED: '{ctx.action}' — the spec does not do what the CSV says "
                 f"({len(problems)}):\n" + _fidelity_report(problems))
