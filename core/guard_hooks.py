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
from core.suite_files import is_suite_file  # noqa: E402
# which files are suites (Robot, Playwright, Maestro flows) is defined once: core/suite_files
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
        # A red that sits ENTIRELY in other cards' specs this branch never touched is not this
        # round's to fix and not its to wait on (ONODE-12's amend round was refused for ONODE-16's
        # red, and vice versa): the files are named, the round reports them, and the chain turns
        # them into a design revision of this card that declares `modifies.cards` for them
        # (core/amend_scope, 6 Nov 2026). Any failure of its own = fix on fail, as always.
        ctx.state["red_elsewhere"] = {}
        ctx.state["red_by_card"] = {}
        if not passed:
            try:
                from core.agent_context import get_issue_key
                from core.amend_scope import environment_red, failing_count, format_red, red_in_other_cards
                own = get_issue_key() or ""
                touched = _branch_changed_files()
                reds = red_in_other_cards(out, own, touched)
                every = red_in_other_cards(out, "", ())
                # a card this contract DECLARES in modifies.cards is this round's own work: its red
                # tests are hers to amend (tool.spec_amend_scope allows exactly those CaseIDs), never
                # "elsewhere". ONODE-29 r10: ONODE-16 was declared, Athena had amended its rows, and
                # the hook still reported it as RED ELSEWHERE — a second automatic revision for
                # work already assigned to this round.
                try:
                    from core.amend_scope import cross_cards
                    from core.tools.apollo_client import get_design_contract
                    declared = cross_cards(get_design_contract(own) or {}) if own else {}
                except Exception:  # noqa: BLE001
                    declared = {}
                ctx.state["red_by_card"] = {k: list(v) for k, v in every.items()}   # report_app_defect reads it
                mine = {k: v for k, v in reds.items() if k in declared}
                reds = {k: v for k, v in reds.items() if k not in declared}
                every = {k: v for k, v in every.items() if k not in declared}
                # many cards red at once = the environment, never one card's amendment to make
                # (ONODE-29 r4: a rate limiter the QA compose never lifted — 146 tests, 9 cards)
                env = environment_red({k: v for k, v in every.items() if k != own}, failing_count(out))
                # ...unless every failure is the SAME response field this card's contract names:
                # one behaviour this card changed, however many cards read it (ONODE-88)
                from core.amend_scope import has_same_change
                if env and has_same_change(out):
                    env = ""
                ctx.state["env_red"] = env
                from core.amend_scope import stack_unresponsive
                if env and stack_unresponsive(out) and ctx.state.get("outage_reruns", 0) < 1:
                    ctx.state["outage_reruns"] = ctx.state.get("outage_reruns", 0) + 1
                    ctx.state["env_red"] = ""
                    return Note("⏳ The stack did not ANSWER during this run: the health check itself timed "
                                "out and the failures are timeouts. That is an outage, not a red — nobody's "
                                "test is wrong. Do NOT edit anything. Call run_project_checks ONCE more now; "
                                "if it comes back red the same way, report BLOCKED quoting the ENVIRONMENT RED "
                                "line. (ONODE-46: the same suite passed 228/228 minutes later.)")
                if env:
                    return Note(f"⛔ {env}. Not yours to fix and not any card's to amend: do NOT edit "
                                f"a spec, do NOT loosen anything. Call task_complete now with status "
                                f"'blocked' and a summary that starts with BLOCKED and quotes that line "
                                f"verbatim — a person fixes the environment and redeploys.")
                ctx.state["red_elsewhere"] = reds
                if mine and not reds and set(every) <= set(mine) | {own}:
                    what = "; ".join(f"{k}: {', '.join(declared.get(k) or v)}" for k, v in sorted(mine.items()))
                    return Note(f"⛔ The red in {sorted(mine)} is DECLARED in this card's contract (modifies.cards) — "
                                f"those tests are YOURS to amend in this round, not someone else's: rewrite exactly "
                                f"{what} in their spec files to the amended CSV rows (tool.spec_amend_scope allows "
                                f"exactly those CaseIDs and nothing else in those files), then run_project_checks "
                                f"again. Do not report them as RED ELSEWHERE.\n"
                                f"If such a row's CSV text is STILL the delivered one (nobody amended it — the test "
                                f"already says what the row says), the row is what is wrong, not the app and not the "
                                f"test: this card's contract changed that behaviour on purpose. Do NOT call "
                                f"report_app_defect. Call dispute_test_row(card=<that card>, case_id=<that row>, …) "
                                f"with what the run shows and the rule of THIS card's contract that makes it so — "
                                f"the chain sends it to the test designer.\n"
                                f"If the row WAS amended (its text already says this card's new behaviour), the test "
                                f"does what it says, and the deployed app does something else, the bug is THIS card's "
                                f"code: report_app_defect(case_id=<that row>, row_expects=…, app_does=…, "
                                f"card=<that card>) — never dispute a row that already says what this card's contract "
                                f"says (ONODE-94: the test designer had nothing to change and the chain stopped).")
                if reds and set(every) == set(reds):
                    return Note(f"⛔ The ONLY red is in other cards' specs that this branch did not "
                                f"touch — {format_red(reds)}. Those tests encode behaviour this card "
                                f"changed; amending them is this card's work, declared in its contract, "
                                f"not yours to improvise: do NOT edit them, do NOT loosen anything. Call "
                                f"task_complete now with status 'blocked' and a summary that starts "
                                f"with BLOCKED and quotes that line verbatim (`{format_red(reds)}`) — "
                                f"the chain turns it into a design revision of this card.")
            except Exception:  # noqa: BLE001 — naming the red is help, never a gate
                pass
        if passed and missing:
            return Note(f"⚠️ NOT A PASS FOR YOUR WORK: the gates passed, but their output never "
                        f"mentions {missing} — the run did not collect the spec(s) you wrote. A "
                        f"spec outside the config's testDir is never executed. Move it under the "
                        f"folder the gate's config covers, then run_project_checks again.")
    elif ctx.action in ("write_file", "append_file") and is_suite_file(ctx.args.get("file_path", "")):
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
    path = ctx.args.get("file_path")
    # A test-maintenance card (ONODE-38, 8 Nov 2026) has no CSV of its own: its deliverable is other
    # cards' tests, amended per `modifies.cards` (the brief in the first message names them). Its
    # OWN missing CSV is expected — say so instead of ordering a stop.
    try:
        from core.agent_context import get_issue_key
        from core.amend_scope import cross_cards
        from core.test_obligations import obligations
        from core.tools.apollo_client import get_design_contract
        key = (get_issue_key() or "").upper()
        contract = get_design_contract(key) if key else None
        from core.amend_scope import is_maintenance_card, _has_own_rows
        # …and so has a CODE card whose own obligations are all unit or inherited and whose QA work is
        # the delivered rows its change broke (24 Dec 2026, ONODE-94 → ONODE-60 TC-022)
        if key and fp.endswith(f"{key}.csv") and (
                is_maintenance_card(contract)
                or (isinstance(contract, dict) and cross_cards(contract) and not _has_own_rows(contract))):
            listed = "; ".join(f"{ck}: {', '.join(ids)}" for ck, ids in sorted(cross_cards(contract).items()))
            why = ("it is a test-maintenance card" if is_maintenance_card(contract)
                   else "every obligation of its own is unit or inherited")
            return Rewrite(f"ℹ️ {key} has no test design CSV of its own, and none is expected: {why}. "
                           f"Its work is the OTHER cards' tests its contract amends "
                           f"(modifies.cards — {listed}). Read those cards' CSVs (their rows were amended), "
                           f"rewrite exactly those tests in their spec files by CaseID, run the suite, "
                           f"publish. Nothing else.")
        # A measure-only card (20 Nov 2026) has no CSV either: its deliverable is the k6 script its
        # first message's PERFORMANCE BUDGETS describe
        from core.perf_budget import is_measurement_card
        if key and fp.endswith(f"{key}.csv") and is_measurement_card(contract):
            return Rewrite(f"ℹ️ {key} has no test design CSV of its own, and none is expected: it is a "
                           f"measure-only card. Its work is the k6 script named in the PERFORMANCE BUDGETS "
                           f"of your first message: write it with those thresholds verbatim, run_k6 it, "
                           f"run the project's checks (the regression must stay green), publish. No "
                           f"functional spec of its own.")
    except Exception:  # noqa: BLE001 — the normal guard below decides
        pass
    logger.warning("⛔ NO-CSV GUARD tripped — instructing Artemis to STOP (no improvising).")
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


# ─────────────────────────────────────────────────────────── tool.no_own_suite_without_rows (Artemis)
_SUITE_WRITES = ("write_file", "append_file", "edit_file")


def own_suite_before(ctx):
    """A card that expects no CSV of its own writes no suite file of its own (ONODE-96, 26 Dec 2026):
    its work is the other cards' tests its contract amends. Refused BEFORE the file exists — Artemis
    has no verb to delete one, so a placeholder written once ships."""
    if ctx.action not in _SUITE_WRITES:
        return None
    path = str(ctx.args.get("file_path") or ctx.args.get("path") or "")
    try:
        from core.suite_files import suite_card
        from core.agent_context import get_issue_key
        key = (get_issue_key() or "").upper()
        if not key or suite_card(path) != key:
            return None
        from core.amend_scope import cross_cards, no_own_suite
        from core.tools.apollo_client import get_design_contract
        contract = get_design_contract(key)
        why = no_own_suite(contract)
        if not why:
            return None
    except Exception:  # noqa: BLE001 — unknown never blocks
        return None
    listed = "; ".join(f"{ck}: {', '.join(ids)}" for ck, ids in sorted(cross_cards(contract).items())) or "none"
    print(f"⛔ NO OWN SUITE — refused {ctx.action} {path} ({why})")
    return Block(f"❌ REFUSED: {path} — {key} has no test design CSV of its own ({why}), so it has no "
                 f"suite file of its own either: a test here would have no row in any CSV. Its work is the "
                 f"OTHER cards' tests its contract amends (modifies.cards — {listed}): rewrite exactly those "
                 f"tests in THEIR spec files by CaseID, run the project's checks, publish. Nothing else.")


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


# ─────────────────────────────────────────────────────────── loop.other_csv_cap (Athena)
_OTHER_CSV = re.compile(r"(?:^|/)test_designs/([A-Z][A-Z0-9]+-\d+)\.csv$")


def other_csv_cap_before(ctx):
    """OTHER CARDS' CSVs ARE NOT THE SPEC. ONODE-29 (7 Nov 2026): Athena read the CSV of every
    delivered card in the project — 12 files, 14 of her 25 steps — saved at step 24 and had no
    step left to finish; the save gate judges format, Covers and amend scope by code, so the
    13th CSV taught her nothing the 2nd had not. Past ATHENA_MAX_OTHER_CSV (3) reads of another
    card's CSV the read is refused with a push to design from the contract. Her own card's CSV
    and the cards her contract's `modifies.cards` names (she must rewrite rows there) are free."""
    import os
    if ctx.action != "read_file":
        return None
    path = str((ctx.args or {}).get("file_path") or "").replace("\\", "/")
    m = _OTHER_CSV.search(path)
    if not m:
        return None
    from core.agent_context import get_issue_key
    own = get_issue_key()
    if not own:
        return None                                   # no card on the thread: nothing to compare
    key = m.group(1)
    if key == own:
        return None
    try:
        from core.amend_scope import cross_cards
        from core.tools.apollo_client import get_design_contract
        if key in cross_cards(get_design_contract(own) or {}):
            return None
    except Exception:                                  # noqa: BLE001 — fail-open on the lookup
        pass
    limit = int(os.getenv("ATHENA_MAX_OTHER_CSV", "3"))
    seen = list(ctx.state.get("others") or [])
    if key in seen[:limit]:
        return None                                   # one of the allowed few, read again
    if key not in seen:
        seen.append(key)
    ctx.state["others"] = seen
    if len(seen) <= limit:
        return None
    left = max(0, int(ctx.info.get("max_steps", 0)) - int(ctx.info.get("step", 0)))
    print(f"⛔ {len(seen)} other cards' CSVs requested ({key} refused) — pushing to design")
    return Block(
        f"⛔ Refused: {path} is the {len(seen)}th OTHER card's CSV you asked for "
        f"({', '.join(seen[:-1])} already read). Another card's CSV is not your spec — the save "
        f"gate checks the row shape, Covers and amend scope by code, and {own}'s contract is the "
        f"only source of its cases. Design {own}'s rows from the contract NOW and call "
        f"save_test_design; you have {left} step(s) left. (A card named in your contract's "
        f"modifies.cards stays readable — you must rewrite rows there.)")


# ─────────────────────────────────────────────────────────── loop.read_cap (Iris)
IRIS_READS = ("read_source", "get_jira_issue", "get_design_contract", "get_design_system", "read_card_mockups")


def read_cap_before(ctx):
    """READING IS NOT DESIGNING. Iris's first dry run on ONODE-24 (7 Nov 2026) spent all 20 steps
    on read_source — five existing mockups and contracts, two test files, then the same contract
    three times — and never saved. Past IRIS_MAX_READS (8) read-only calls with no save, the
    read is refused with a push to draw: she has the card, the contract, the design system (or
    the brief to create it) and the existing screen; the save gate names every gap at once."""
    import os
    if ctx.action not in IRIS_READS:
        ctx.state["reads"] = 0
        return None
    ctx.state["reads"] = ctx.state.get("reads", 0) + 1
    limit = int(os.getenv("IRIS_MAX_READS", "8"))
    if ctx.state["reads"] <= limit:
        return None
    ctx.state["reads"] = 0
    left = max(0, int(ctx.info.get("max_steps", 0)) - int(ctx.info.get("step", 0)))
    print(f"⛔ {limit}+ reads, nothing saved — pushing Iris to draw")
    return Block(
        f"⛔ {limit} read-only calls in a row and no mockup saved ({ctx.action} was the last). Stop reading: "
        f"you have the card, the contract, the design system (or the brief to create it) and the screen "
        f"the app already has. Write the design plan, the tokens, the guide and the mockup NOW and call "
        f"save_ui_contract — its ❌ lists every gap at once, which is worth more than another file. "
        f"You have {left} step(s) left.")


# ─────────────────────────────────────────────────────────── loop.repeat_call (Athena, Iris)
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
    if ctx.action in g.WRITES and (ctx.result or {}).get("success") \
            and "[ERROR]" not in str((ctx.result or {}).get("output", ""))[:40]:
        g.workspace_changed()          # what was read or run before may answer differently now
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
def _norm_test(s: str) -> str:
    """A test's text without comments, whitespace runs or trailing closers — what it DOES."""
    s = re.sub(r"/\*[\s\S]*?\*/", " ", s)
    s = re.sub(r"(?m)^\s*//[^\n]*$", " ", s)
    return re.sub(r"[\s});]+$", "", re.sub(r"\s+", " ", s)).strip()


def _spec_problems(path: str) -> list:
    """Fidelity problems of a spec, judged by what THIS round touched: a test that is new or
    changed against origin/main, or whose CSV row is new or changed. An untouched test under an
    untouched row is that card's own business. ONODE-40 (8 Nov 2026): amending ONODE-16's TC-017
    put ONODE-16.spec.ts on the branch, and the publish was refused for TC-013 — a delivered test
    nobody touched, whose row a different revision owned — the same mistake the CSV gate made
    before it judged by delta (ONODE-32)."""
    import os
    from core.config import settings
    from agents.artemis.agent import _check_spec_fidelity, _spec_cases
    ws = settings.AGENT_WORKSPACE
    full = path if os.path.isabs(path) else os.path.join(ws, path)
    if not os.path.isfile(full):
        return []
    problems = _check_spec_fidelity(full, ws)
    if not problems:
        return []
    try:
        from core.tools.git_ops import run_git_cmd
        import csv as _csv
        import io as _io
        rel = os.path.relpath(full, ws).replace("\\", "/")
        key = re.sub(r"\.(spec|test)\.[cm]?[jt]sx?$", "", os.path.basename(rel), flags=re.I)
        old_spec = str(run_git_cmd(f"git show origin/main:{rel}", cwd=ws, check=False) or "")
        if not old_spec or "fatal:" in old_spec[:200] or "test(" not in old_spec:
            return problems                                  # a new spec: everything is this round's
        with open(full, encoding="utf-8") as f:
            now_cases = _spec_cases(f.read())
        old_cases = _spec_cases(old_spec)

        def rows(text):
            try:
                return {(r.get("CaseID") or "").strip().upper(): r for r in _csv.DictReader(_io.StringIO(text))}
            except Exception:  # noqa: BLE001
                return {}
        old_csv = str(run_git_cmd(f"git show origin/main:test_designs/{key}.csv", cwd=ws, check=False) or "")
        csv_path = os.path.join(ws, "test_designs", f"{key}.csv")
        now_csv = open(csv_path, encoding="utf-8").read() if os.path.isfile(csv_path) else ""
        old_rows, now_rows = rows(old_csv), rows(now_csv)
    except Exception:  # noqa: BLE001 — no baseline readable = judge everything, as before
        return problems
    keep = []
    for p in problems:
        m = re.match(r"(TC-\d+):", p)
        tc = m.group(1).upper() if m else None
        if tc is None or tc not in old_cases or tc not in now_cases \
                or _norm_test(now_cases[tc]) != _norm_test(old_cases[tc]) \
                or old_rows.get(tc) != now_rows.get(tc):
            keep.append(p)
    return keep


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


def _branch_changed_files() -> list:
    """Every path this branch changed against origin/main, committed or not. [] without git."""
    try:
        from core.config import settings
        from core.tools.git_ops import run_git_cmd
        ws = settings.AGENT_WORKSPACE
        out = str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=ws, check=False) or "")
        out += "\n" + str(run_git_cmd("git diff --name-only HEAD", cwd=ws, check=False) or "")
        out += "\n" + str(run_git_cmd("git ls-files --others --exclude-standard", cwd=ws, check=False) or "")
        return [p.strip() for p in out.splitlines() if p.strip()]
    except Exception:
        return []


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
        # THIS card's specs (named after it) — and the other cards' specs its contract declares it
        # amends (`modifies.cards`, core/amend_scope): those are checked against THEIR CSVs. Any
        # other card's file is its own round's business.
        keys = {key}
        try:
            from core.amend_scope import cross_cards
            from core.tools.apollo_client import get_design_contract
            keys |= set(cross_cards(get_design_contract(key)))
        except Exception:  # noqa: BLE001 — no contract readable = own specs only
            pass
        return [p for p in _branch_changed_files()
                if _SPEC_FILE.search(p) and any(k in p.upper() for k in keys)]
    except Exception:
        return []


_SPEC_DDL = re.compile(r"\b(?:db|pool|client)\s*\.\s*(?:exec|query)\s*\(\s*[`'\"][^`'\"]*?"
                       r"\b((?:ALTER|DROP)\s+(?:TABLE|INDEX|SEQUENCE|SCHEMA|VIEW)\b[^`'\";]*|TRUNCATE\b[^`'\";]*)",
                       re.IGNORECASE)


def _spec_schema_problems(path: str) -> list:
    """Tests this round wrote or changed that alter the SCHEMA through the database fixture — the
    parallel suite shares it. ONODE-58 TC-009 (16 Nov 2026): the row said "the passes table is
    unavailable" and the test made it so with `ALTER TABLE passes RENAME TO …`; two more cards
    did the same that day and another card's test failed on `relation "passes" does not exist`.
    A delivered test nobody touched is left alone (it is a card's to retire, not this round's)."""
    import os
    try:
        from core.config import settings
        from core.tools.git_ops import run_git_cmd
        from agents.artemis.agent import _spec_cases
        ws = settings.AGENT_WORKSPACE
        full = path if os.path.isabs(path) else os.path.join(ws, path)
        if not os.path.isfile(full):
            return []
        with open(full, encoding="utf-8") as f:
            new = _spec_cases(f.read())
        rel = os.path.relpath(full, ws).replace("\\", "/")
        delivered = str(run_git_cmd(f"git show origin/main:{rel}", cwd=ws, check=False) or "")
        old = _spec_cases(delivered) if delivered and "fatal:" not in delivered[:200] else {}
        norm = lambda t: re.sub(r"\s+", " ", t or "").strip()   # noqa: E731
        problems = []
        for tc, body in new.items():
            m = _SPEC_DDL.search(body)
            if m and norm(old.get(tc)) != norm(body):
                problems.append(
                    f"{os.path.basename(rel)} {tc}: the test changes the SCHEMA the parallel suite shares "
                    f"(`{' '.join(m.group(1).split())[:80]}`). While it holds, every other test's table is "
                    f"gone. Do not write it. A row that can only be shown by breaking the database is not "
                    f"automatable on this stack: leave the test out and end the round naming the row "
                    f"(`BLOCKED: contract gap — <row> needs a database fault; it belongs to the unit layer`)")
        return problems
    except Exception:  # noqa: BLE001 — no evidence, no gate
        return []


def spec_fidelity_after(ctx):
    """A spec just written is compared with its CSV row by row; the agent hears it at once."""
    path = str((ctx.args or {}).get("file_path", ""))
    if ctx.action not in ("write_file", "append_file") or not _SPEC_FILE.search(path):
        return None
    if path not in ctx.state.setdefault("specs", []):
        ctx.state["specs"].append(path)
    problems = _spec_schema_problems(path) + _spec_problems(path)
    if problems:
        return Note(f"⚠️ This spec does not automate its CSV rows faithfully ({len(problems)}):\n"
                    + _fidelity_report(problems))
    return None


# ─────────────────────────────────────────────────────────── tool.spec_amend_scope (Artemis, playwright)
def _spec_scope_problems(path: str) -> list:
    """Tests of a DELIVERED spec (on origin/main) that this branch changed or dropped without a
    declaration — the spec twin of Athena's CSV amend scope (core/artifact_diff).

    ONODE-16's amend round (6 Nov 2026): the contract declared TC-016, and Artemis rewrote the
    whole delivered file — 19 green tests regenerated, TC-013/TC-015 re-automated her own way —
    because nothing held a spec to its delivered text the way the CSV gate holds rows. A test is
    keyed by its CaseID (`_spec_cases`); the allowed set is the file's card's `modifies.cases`
    plus the current card's `modifies.cards[<file's card>]` (core/amend_scope). Additions are
    free; shared hooks, imports and helpers are not compared. Fail-open: no git, no baseline, no
    CaseIDs = nothing to hold."""
    import os
    try:
        from core.config import settings
        from core.tools.git_ops import run_git_cmd
        from core.ticket_key import TICKET_KEY_RE
        from agents.artemis.agent import _spec_cases
        from core.agent_context import get_issue_key
        from core.amend_scope import allowed_cases
        from core.tools.apollo_client import get_design_contract
        ws = settings.AGENT_WORKSPACE
        full = path if os.path.isabs(path) else os.path.join(ws, path)
        if not os.path.isfile(full):
            return []
        rel = os.path.relpath(full, ws).replace("\\", "/")
        m = TICKET_KEY_RE.search(os.path.basename(rel).upper())
        if not m:
            return []
        file_key = m.group(0)
        delivered = str(run_git_cmd(f"git show origin/main:{rel}", cwd=ws, check=False) or "")
        if not delivered or "fatal:" in delivered[:200] or "test(" not in delivered:
            return []                                   # a new spec: nothing delivered to keep
        with open(full, encoding="utf-8") as f:
            current = f.read()
        old, new = _spec_cases(delivered), _spec_cases(current)
        if not old:
            return []
        allowed = set(allowed_cases(file_key, get_issue_key() or file_key, get_design_contract))
        # A test of ANOTHER card that this card's contract declares follows its ROW, never leads it.
        # ONODE-60 (16 Nov 2026): the contract declared ONODE-12 TC-004, the test designer had not
        # amended the row, and the test was rewritten "to match its amended row" — there was none.
        # The suite went green, the PR merged, and main held a spec and a CSV saying opposite
        # things. The declared CaseIDs whose row no commit of this card has touched yet:
        ahead = set()
        own = (get_issue_key() or "").strip().upper()
        if own and own != file_key:
            try:
                from core.amend_scope import cross_cards, csv_amended_on_main
                declared = {str(x).upper() for x in cross_cards(get_design_contract(own) or {}).get(file_key, [])}
                if declared and csv_amended_on_main(ws, file_key, own) is False:
                    ahead = declared
            except Exception:  # noqa: BLE001
                ahead = set()
        # whitespace is free, and so is the tail: `_spec_cases` slices a test up to the NEXT test, so
        # the last test carries the describe's closing `});` — a test added after it would read
        # as a change to it. Trailing closers are not the test.
        # …and comments are not the test either: `_spec_cases` also carries the NEXT test's banner
        # comment, so retiring that next test read as a change to this one (ONODE-23, 8 Nov 2026:
        # deleting the retired TC-014 "changed" TC-013, and no file satisfied both guards)
        def norm(s):
            s = re.sub(r"/\*[\s\S]*?\*/", " ", s)
            s = re.sub(r"(?m)^\s*//[^\n]*$", " ", s)
            return re.sub(r"[\s});]+$", "", re.sub(r"\s+", " ", s)).strip()
        problems = []
        _SPEC_DELIVERED.clear()
        # a delivered test whose ROW is no longer in the card's CSV on main may always go: the CSV
        # is the spec, and that row's retirement already passed gate 2 under a declaration. ONODE-23
        # (8 Nov 2026): TC-014's row was retired, a later revision re-set modifies.cases without it,
        # and the test could then neither stay (fidelity) nor go (this check).
        rows_on_main = None
        csv_main = str(run_git_cmd(f"git show origin/main:test_designs/{file_key}.csv", cwd=ws, check=False) or "")
        if csv_main and "fatal:" not in csv_main[:200]:
            rows_on_main = {m.upper() for m in re.findall(r"(?m)^(TC-\d+),", csv_main)}
        for tc, body in old.items():
            if tc in ahead and tc in new and norm(new[tc]) != norm(body):
                problems.append(
                    f"{file_key} {tc}: {own}'s contract declares this test, but its ROW in "
                    f"test_designs/{file_key}.csv is still the delivered text — no commit of {own} has "
                    f"touched that file on origin/main. A test follows its row, never leads it: restore "
                    f"the delivered test, run, and when it is red call dispute_test_row(card='{file_key}', "
                    f"case_id='{tc}', …) with the rule of {own}'s contract — the test designer amends the "
                    f"row, and the test is rewritten from it in the next round")
                _SPEC_DELIVERED[f"{file_key} {tc}"] = body
                continue
            if tc in allowed:
                continue
            if tc not in new:
                if rows_on_main is not None and tc not in rows_on_main:
                    continue
                problems.append(f"{file_key} {tc}: a DELIVERED test was REMOVED and no contract declares it")
                _SPEC_DELIVERED[f"{file_key} {tc}"] = body
            elif norm(new[tc]) != norm(body):
                problems.append(f"{file_key} {tc}: a DELIVERED test was CHANGED and no contract declares it")
                _SPEC_DELIVERED[f"{file_key} {tc}"] = body
        return problems
    except Exception:  # noqa: BLE001 — the scope check is a gate on evidence; no evidence, no gate
        return []


_SPEC_DELIVERED: dict = {}   # "<KEY> <TC>" -> the delivered body, for the report (7 Nov 2026)


def _spec_scope_report(problems: list) -> str:
    shown = "\n".join(f"  - {p}" for p in problems[:15])
    more = f"\n  … and {len(problems) - 15} more" if len(problems) > 15 else ""
    # the delivered text of each offending test, so it can be restored exactly — ONODE-29 r22:
    # Artemis said "I cannot diff against origin/main", guessed for six turns and ran out of steps
    restore = ""
    for name in [p.split(":", 1)[0] for p in problems[:4]]:
        body = _SPEC_DELIVERED.get(name)
        if body:
            restore += f"\n\n--- DELIVERED {name} (restore it exactly) ---\n{body.rstrip()[:3000]}"
    return (f"{shown}{more}\n👉 A delivered test is the spec: reproduce it byte for byte — its "
            f"delivered text is below. Keep every test you were not asked to change exactly as it was. "
            f"Only the CaseIDs a contract declares (this card's `modifies.cases`, or another card's "
            f"`modifies.cards` naming this file) may change or go; adding tests is always fine. If a "
            f"delivered test is wrong, that is a finding for task_complete, not an edit.{restore}")


def spec_amend_scope_after(ctx):
    """A spec just written is compared with its delivered version; the agent hears it at once."""
    path = str((ctx.args or {}).get("file_path", ""))
    if ctx.action not in ("write_file", "append_file") or not _SPEC_FILE.search(path):
        return None
    problems = _spec_scope_problems(path)
    if problems:
        return Note(f"⚠️ This spec changes delivered tests nobody declared ({len(problems)}):\n"
                    + _spec_scope_report(problems))
    return None


def spec_amend_scope_before(ctx):
    """Publishing is refused while a delivered test on the branch changed without a declaration."""
    if ctx.action not in _PUBLISH:
        return None
    problems = [p for s in _branch_specs() for p in _spec_scope_problems(s)]
    if not problems:
        return None
    print(f"⛔ SPEC AMEND SCOPE — blocked {ctx.action} ({len(problems)} problem(s))")
    return Block(f"❌ BLOCKED: '{ctx.action}' — delivered tests changed without a declaration "
                 f"({len(problems)}):\n" + _spec_scope_report(problems))


def spec_fidelity_before(ctx):
    """Publishing is refused while any spec this round wrote still disagrees with its CSV."""
    if ctx.action not in _PUBLISH:
        return None
    specs = list(dict.fromkeys(list(ctx.state.get("specs", [])) + _branch_specs()))
    problems = [p for s in specs for p in _spec_schema_problems(s) + _spec_problems(s)]
    if not problems:
        return None
    print(f"⛔ SPEC FIDELITY — blocked {ctx.action} ({len(problems)} problem(s))")
    return Block(f"❌ BLOCKED: '{ctx.action}' — the spec does not do what the CSV says "
                 f"({len(problems)}):\n" + _fidelity_report(problems))


# ─────────────────────────────────────────────────────────── tool.untrusted_fenced (every reader)
from core.untrusted import SOURCES as _SOURCES
UNTRUSTED_READS = tuple(_SOURCES)       # OLY-62: the registry in core/untrusted.py decides


def untrusted_fenced_after(ctx):
    """Card / KB / mockup text reaches the model between markers that say people outside the run
    wrote it (core/untrusted.py, spotlighting by delimiting). The code that parses the tool's
    output reads `raw_output` (guard_runtime keeps it when a hook changes `output`)."""
    from core.untrusted import fence, flags, is_fenced, record, source_of
    kind = source_of(ctx.action)
    # a FAILED read of the card says nothing an outsider wrote; a failed RUN prints the test's and
    # the app's output — the part most worth fencing (OLY-62)
    if not kind or (kind in ("card", "kb", "repo") and not (ctx.result or {}).get("success", True)):
        return None
    out = str((ctx.result or {}).get("output", ""))
    if not out.strip() or is_fenced(out):
        return None
    a = ctx.args if isinstance(ctx.args, dict) else {}
    where = str(a.get("issue_key") or a.get("question") or a.get("file_path") or a.get("path")
                or a.get("command") or "")[:80]
    found = flags(out)
    if found:
        print(f"⚠️ instruction-shaped text in {ctx.action} ({where}): {[k for k, _ in found]}")
        record(ctx.action, where, found, ctx.agent)
    return Rewrite(fence(out, ctx.action, where, kind))
