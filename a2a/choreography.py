"""A2A choreography — which agent reacts to which event.

This is the pipeline expressed as events instead of a script. Each handler wraps an
agent's run function, sets its identity, and RETURNS the follow-up event(s) it produced —
so the chain drives itself:

    design.requested → Prometheus → design.ready
    design.ready     → Themis (tier-2 gate #1: design) → design.approved | design.rejected
    design.approved  → Athena (test CSV → testcsv.ready)          [serialized: one model at a time]
    testcsv.ready    → Themis (tier-2 gate #2: tests) → testcsv.approved | testcsv.rejected
    testcsv.approved → Hephaestus (code→PR)
    code.ready       → Themis (tier-2 gate #3: code)  → code.reviewed | code.approved/rejected
    code.merged      → Hermes (deploy)       → deploy.done
    deploy.done      → Artemis (gated tests) → tests.passed / tests.failed

Gate #3 (code review) is OPT-IN via THEMIS_GATE3_MODE (off | advisory | blocking | auto),
per project with THEMIS_<PREFIX>_GATE3_MODE — SOB2 reserves its own merge button, so `auto`
(which merges for you) can never be right there while PLRS may want it. Resolved through
settings.gate3_mode_for(issue_key):
after Hephaestus opens the PR we diff its workspace and, when the mode is on, hand the diff to
Themis. It's off by default because — unlike gates #1/#2 — code review has no deterministic
oracle, so the LLM verdict is advice, not a hard gate (see the config comment).

Human stays at the PR-merge boundary (the circuit breaker): Hephaestus opens a PR and the
chain pauses until 'code.merged' is emitted. Three emitters exist (SCRUM-59): gate #3 in auto
mode merges and emits in-process; the gateway's /webhooks/github translates a GitHub merge
event (needs a stable tunnel); and run_merge_watcher.py polls GitHub from the host and enters
the chain for any merged PR whose code is not on QA yet — so a human merge is never lost even
when no engine is running at the time.
"""
import logging
import os
import re
import sys
import threading
from core.config import settings
from core.tools.git_ops import run_git_cmd
from a2a.bus import make_event

logger = logging.getLogger("A2A.choreography")

# chars of patch carried on the code.ready event (review_code re-caps with the same knob) —
# configurable because the honest reviewer REJECTs what it cannot see: a truncated diff reads as
# "cannot verify" (PLRS-103's real diff is 12k+ and got cut by the old hardcoded 12000)
_DIFF_CAP = settings.THEMIS_GATE3_DIFF_CAP


CHAIN_RESUME_DELAY_S = int(os.getenv("CHAIN_RESUME_DELAY_S", "90"))
CHAIN_RESUMES = int(os.getenv("CHAIN_RESUMES", "1"))


def _run_resuming(run_fn, task: str, agent: str, key: str, **kw):
    """Run an agent's round under a job id the chain knows, and when the round HALTS (None: an
    LLM transport failure, never a verdict) wait and resume it from its checkpoint — once by
    default. ONODE-29 (7 Nov 2026): DeepSeek answered 500 for a few minutes twice in one hour;
    Athena at step 18 with her CSV already pushed and Hephaestus at step 3 each halted, the
    chain quiesced, and a person had to restart it — the checkpoint had everything."""
    import time
    import uuid
    from core import chain_pause
    from core.llm_client import spent_since, LONG_SPENT_S
    job_id = f"{agent.lower()[:4]}_{key.lower().replace('-', '')}_{uuid.uuid4().hex[:6]}"
    t0 = time.time()
    res = None
    paused_job = chain_pause.take(key, agent)   # OLY-59: a chain resumed after a spent balance
    if paused_job:
        logger.warning(f"▶️ {agent} continues {key} from its paused job {paused_job}")
        res = run_fn(task, job_id=paused_job, resume=True, **kw)
        if isinstance(res, str) and res.startswith("❌ Cannot"):
            logger.warning(f"⚠️ {res[:160]} — a fresh round instead")
            res = run_fn(task, job_id=job_id, **kw)
        else:
            job_id = paused_job
    else:
        res = run_fn(task, job_id=job_id, **kw)
    tries = 0
    while res is None and tries < CHAIN_RESUMES and not _run_cap_reached():
        spent = spent_since(agent, t0)
        if spent and spent.get("wait_s", 0) >= LONG_SPENT_S:
            break   # a spent balance answers the same in 90 s — pause below, resume when it is back
        tries += 1
        logger.warning(f"⏸️ {agent} halted on {key} (job {job_id}) — resuming from its checkpoint in "
                       f"{CHAIN_RESUME_DELAY_S}s ({tries}/{CHAIN_RESUMES})")
        time.sleep(CHAIN_RESUME_DELAY_S)
        res = run_fn(task, job_id=job_id, resume=True, **kw)
    if res is None:
        spent = spent_since(agent, t0)
        if spent and spent.get("wait_s", 0) >= LONG_SPENT_S:
            from a2a.bus import CURRENT
            chain_pause.record(key, agent, job_id, getattr(CURRENT, "event", None), spent)
            logger.error(f"⏸️ {agent} halted on {key}: the provider says its quota/balance is spent "
                         f"({spent.get('model')}). Paused and recorded — the KB sync round resumes it "
                         f"when the provider answers (python -m core.chain_pause)")
            try:
                from core.tools.jira_ops import add_issue_comment
                add_issue_comment(key, f"⏸️ The chain paused at {agent}: the model provider says its quota "
                                       f"or balance is spent ({spent.get('model')}). It resumes on its own "
                                       f"when the provider answers again (core/chain_pause.py).")
            except Exception:  # noqa: BLE001
                pass
        else:
            logger.error(f"⏸️ {agent} still halted on {key} after {tries} resume(s) — the chain pauses; "
                         f"resume by hand: job_id={job_id!r}")
    return res


def _run_cap_reached() -> bool:
    """The run's token cap is spent — a halt no resume can cure (every call is refused until a
    person raises the cap). r20: three resumes against a spent cap, two minutes apart."""
    try:
        from core.agent_context import get_run_id
        from core.token_usage import run_total_tokens
        cap = settings.RUN_TOKEN_CAP
        rid = get_run_id()
        return bool(cap > 0 and rid and run_total_tokens(rid) >= cap)
    except Exception:  # noqa: BLE001
        return False


def _ok(result: str) -> bool:
    """Did the agent's round deliver? A round that ended with NO result is not a success: every
    agent returns None when its loop HALTED (token cap, LLM outage, kill — resumable, not done).
    ONODE-15: Artemis halted at step 20 on the run's token cap with every gate red, returned None,
    and None read as "no failure marker" — tests.passed, and the red team ran on it."""
    r = (result or "").strip()
    if not r or r.startswith("⏸️"):
        return False
    return not r.startswith(("Error", "Failed", "❌", "⛔"))


def _key(event: dict) -> str:
    return event.get("payload", {}).get("issue_key", "")


# --- handlers -------------------------------------------------------------

MAX_DESIGN_REVISIONS = 2


def _first_design_round(key: str, payload: dict) -> bool:
    """A round gate 0 judges: not a revision (gaps / revision), not an Aegis fix card (its text is
    the red team's replay), not a card whose contract is already published (it was ready once)."""
    if payload.get("gaps") or payload.get("revision") or payload.get("finding_id"):
        return False
    try:
        from core.tools.apollo_client import get_design_contract
        return not get_design_contract(key)
    except Exception:  # noqa: BLE001 — cannot tell = judge the card; gate 0 itself fails open on Jira
        return True


def on_design_requested(event):
    key = _key(event)
    payload = event.get("payload", {})
    _take_csv_only(key)   # a design revision may change code: the developer is never skipped after one
    # gate 0 (15 Nov 2026): a card's FIRST design round starts only when the card says what is
    # wanted, how anyone will know it is done and what it does not touch — before any token is spent
    if _first_design_round(key, payload):
        settings.CURRENT_AGENT_NAME = "Themis"
        from agents.themis.agent import card_readiness
        gate = card_readiness(key)
        if not gate["ready"]:
            logger.error(f"🚦 {key}: card not ready to design (missing {gate['missing']}, open questions "
                         f"{len(gate['open_questions'])}) — the chain does not start; the card says what to add")
            return []
    settings.CURRENT_AGENT_NAME = "Prometheus"
    from agents.prometheus.agent import run_prometheus_task
    task = f"Design the technical Design Contract for Jira Ticket: {key}"
    # A revision carries the reviewer's own words into the new round — Prometheus starts from
    # the gaps rather than from a blank page, which is the whole point of having a reviewer.
    if payload.get("gaps"):
        gaps = "\n".join(f"  - {g}" for g in payload["gaps"])
        who = payload.get("requested_by") or "Themis"
        task += (f"\n\nTHIS IS A REVISION. {who} REJECTED the previous contract: "
                 f"{payload.get('summary', '')}\n{gaps}\n"
                 f"Read the published contract (get_design_contract), then send ONLY the changes with "
                 f"revise_design_contract (set / append / replace / retire — never a rewrite of the whole "
                 f"contract), and publish_design_contract when it saves.")
    # A FIX CARD is told the requests that show the hole, as the replay sends them — the card's own
    # words may describe something else (ONODE-68's title said "unmatched routes"; the hole was a
    # malformed header on any route).
    try:
        from core import security_probe as _sp
        for _f in _sp.open_fix_findings(key):
            _brief = _sp.replay_brief(_f)
            if _brief:
                task += (f"\n\nTHIS IS THE FIX CARD OF {_f.get('id')} — \"{str(_f.get('title') or '')[:200]}\". The card is "
                         f"done when that finding's replay stops showing the hole. The replay's evidence requests:\n"
                         f"{_brief}\nYour contract must say what THESE requests answer after the fix (an "
                         f"error_contract entry and a worked example that carry what they send). Why the hole "
                         f"exists, in the red team's words: {str(_f.get('impact') or '')[:700]}")
    except Exception as e:  # noqa: BLE001 — the brief is help, never a reason not to design
        logger.warning(f"could not read {key}'s finding for the design brief: {e}")
    res = _run_resuming(run_prometheus_task, task, "Prometheus", key)
    if _ok(res):
        # early blast radius (advisory, never a gate): เดินกราฟจาก files_to_touch ของ contract
        # ที่เพิ่ง publish แล้วแปะบนการ์ด — เตือน "ใบนี้ย่านเดียวกับการ์ดไหน" ก่อนเขียนโค้ด
        # บรรทัดแรก. พังก็ข้าม — chain ห้ามสะดุดเพราะของเสริม
        try:
            from tools.blast_radius import early_advisory
            advisory = early_advisory(key)
            if advisory:
                from core.tools.jira_ops import add_issue_comment
                posted = add_issue_comment(key, advisory)
                logger.info(f"🔭 early blast radius for {key}: "
                            f"{'posted to Jira' if posted else 'computed (Jira post failed)'}")
        except Exception as e:
            logger.warning(f"early blast radius skipped for {key}: {e}")
        return [make_event("design.ready", {"issue_key": key,
                                            "revision": payload.get("revision", 0)})]
    return []


def on_design_ready_review(event):
    """Tier-2 gate: Themis judges the Design Contract before any build work starts.
    APPROVE -> design.approved (fans out to Athena + Hephaestus); REJECT -> design.rejected."""
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import review_design, advance_card, needs_ui
    # a card people meet through a screen is not designed until its UI contract exists: hand it
    # to Iris first; her publish re-emits design.ready with the `ui` section in place (5 Nov 2026).
    # The bus fans handlers out in parallel threads, so this is a hand-off, not a second handler.
    if needs_ui(key) and not event.get("payload", {}).get("ui_done"):
        logger.info(f"🎨 {key}: UI card without a ui section — Iris first")
        return [make_event("ui.requested", {"issue_key": key,
                                            "revision": event.get("payload", {}).get("revision", 0)})]
    res = review_design(key)
    if res.get("approved"):
        advance_card(key, "building")   # the build starts here: the board says so
        return [make_event("design.approved", {"issue_key": key})]
    return [make_event("design.rejected", {"issue_key": key,
                                           "gaps": res.get("gaps", []),
                                           "summary": res.get("summary", ""),
                                           "revision": event.get("payload", {}).get("revision", 0)})]


def on_ui_requested(event):
    """Iris writes the `ui` section + mockup on the card's branch and publishes; the contract then
    goes back to Themis (design.ready with ui_done) for the review that was deferred."""
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Iris"
    from agents.iris.agent import run_iris_task
    gaps = event.get("payload", {}).get("gaps") or []
    task = f"Design the UI contract and mockup for Jira ticket {key}."
    if gaps:
        task += ("\n\nGate 1 REJECTED the ui/mockup already on the branch — fix every gap below and save again:\n"
                 + "\n".join(f"  - {g}" for g in gaps))
    res = _run_resuming(run_iris_task, task, "Iris", key)
    if _ok(res):
        return [make_event("design.ready", {"issue_key": key, "ui_done": True,
                                            "revision": event.get("payload", {}).get("revision", 0)})]
    logger.error(f"🎨 {key}: Iris did not deliver a UI contract — the chain pauses: {str(res)[:300]}")
    return []


def on_design_rejected(event):
    """Send it BACK to Prometheus with the reasons — a review nobody acts on is not a gate.

    This used to log and stop, so a rejected design simply never became anything: the one
    agent that could fix it never heard. Now the gaps ride back into a fresh design round,
    bounded by MAX_DESIGN_REVISIONS so a contract the reviewer will never accept stops
    instead of looping forever.
    """
    key = _key(event)
    payload = event.get("payload", {})
    revision = int(payload.get("revision", 0)) + 1
    logger.warning(f"⛔ design.rejected for {key} (revision {revision}): "
                   f"{payload.get('summary')} | gaps={payload.get('gaps')}")
    if revision > MAX_DESIGN_REVISIONS:
        logger.error(f"⛔ {key}: {MAX_DESIGN_REVISIONS} revisions did not satisfy Themis — "
                     f"stopping. A human decides whether the contract or the reviewer is wrong.")
        return []
    gaps = [str(g) for g in (payload.get("gaps") or [])]
    if gaps and all(g.startswith(("ui:", "mockup:", "design:", "ui.")) for g in gaps):
        # every gap is Iris's (the section, the mockup, its design): Prometheus cannot fix a picture,
        # and sending him the gaps re-published the same contract until MAX_DESIGN_REVISIONS (7 Nov 2026)
        logger.warning(f"🎨 {key}: gate 1's gaps are all in the ui/mockup — back to Iris, not Prometheus")
        return [make_event("ui.requested", {"issue_key": key, "revision": revision, "gaps": gaps})]
    return [make_event("design.requested", {"issue_key": key,
                                            "gaps": payload.get("gaps", []),
                                            "summary": payload.get("summary", ""),
                                            "revision": revision})]


def _acceptance_ids(key: str):
    """The card's acceptance obligations (both/acceptance layers), or None when its contract
    cannot be read (then the normal path runs — never skip QA on a guess)."""
    try:
        from core.tools.apollo_client import get_design_contract
        from core.test_obligations import obligations
        contract = get_design_contract(key)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(contract, dict) or not contract:
        return None
    return [o.id for o in obligations(contract) if o.acceptance]


def _no_test_design(key: str) -> bool:
    """Nothing for the test designer: no acceptance obligation of its own AND no other card's
    delivered tests to amend. A test-maintenance card (8 Nov 2026: make the txn_id the mocks of
    ONODE-8/ONODE-12 hand out each test's own) has no acceptance id of its own — its whole
    deliverable is `modifies.cards` — and the old shortcut skipped Athena and Artemis for it."""
    if _acceptance_ids(key) != []:
        return False
    try:
        from core.tools.apollo_client import get_design_contract
        from core.amend_scope import cross_cards
        return not cross_cards(get_design_contract(key) or {})
    except Exception:  # noqa: BLE001 — unknown = the normal path runs
        return False


def _has_perf_budgets(key: str) -> bool:
    try:
        from core.tools.apollo_client import get_design_contract
        from core.perf_budget import budgets
        return bool(budgets(get_design_contract(key) or {}))
    except Exception:  # noqa: BLE001
        return False


def _no_qa_work(key: str) -> bool:
    """Nothing for the QA automator either: no test design AND no performance budget. A budget is
    QA work with no CSV row — k6 on the perf stack (20 Nov 2026: a measure-only card had no
    acceptance id, so the deploy step ran the regression and k6 never ran)."""
    return _no_test_design(key) and not _has_perf_budgets(key)


def _measurement_only(key: str) -> bool:
    """A card that only measures delivered endpoints (core/perf_budget.is_measurement_card)."""
    try:
        from core.tools.apollo_client import get_design_contract
        from core.perf_budget import is_measurement_card
        return is_measurement_card(get_design_contract(key))
    except Exception:  # noqa: BLE001
        return False


# A disputed row the QA stack cannot make true AT ALL is the contract's layer, not Athena's row.
# ONODE-35 r3 (8 Nov 2026): the contract put X1/X11/B1 (the rate limiter) and E9 (a database
# fault) at the acceptance layer while its own qa_isolation lifts the limiter on QA; Covers then
# REQUIRED Athena to write those rows, Artemis disputed them, and the disputes came back to the one
# agent who cannot move an obligation's layer.
DISPUTE_LAYER_NOTE = (
    "If a disputed row can never be true on the deployed QA stack — the contract itself says QA does "
    "not show that behaviour (its shared_state.qa_isolation lifts it there) or it needs a fault QA "
    "cannot induce (the database raising) — the row is not yours to fix: the CONTRACT puts its "
    "obligation id at the acceptance layer. Do not rewrite it into something else and do not keep "
    "it: end the round BLOCKED, naming the contract gap and the ids (\"contract gap: X1, B1 cannot "
    "be shown on QA — test_layers must say unit\"). Prometheus moves them; the next round drops the "
    "rows that only covered them ({\"CaseID\": \"TC-001\", \"retire\": true}).")


def on_design_approved_athena(event):
    key = _key(event)
    payload = event.get("payload", {})
    # A card whose contract puts EVERY obligation in the unit layer gives QA nothing to automate
    # (ONODE-17: an operational script a person runs from a runbook). Athena was asked anyway,
    # every row shape was refused — correctly — and the round died after 8 rejections with no way
    # to finish. The contract decides: no acceptance obligation → no test design round.
    if not payload.get("gaps") and _no_test_design(key):
        logger.info(f"🧪 {key}: the contract has no acceptance obligations — no test design round")
        return [make_event("testcsv.approved", {"issue_key": key, "no_acceptance": True})]
    settings.CURRENT_AGENT_NAME = "Athena"
    from agents.athena.agent import run_athena_task
    task = (f"Design test cases for {key}. Read the design contract via ask_apollo, "
            f"derive expected values with rules-as-code, then save/commit/push/PR.")
    disputes = _CSV_DISPUTES.pop(key, []) or _pop_persisted_disputes(key)
    if disputes:
        _persist_disputes(key, [])
    # A revision carries the reviewer's words, the same way a design revision does — Athena
    # starts from the gaps, on the branch her last round pushed (git_setup_workspace resumes it).
    if payload.get("advisor") and payload.get("gaps"):
        # gate 2 APPROVED; its advisor questions rows — she fixes them or answers why they stand
        from core.advisor_notes import task_text as _advisor_task
        task += _advisor_task(payload["gaps"])
    elif payload.get("gaps"):
        gaps = "\n".join(f"  - {g}" for g in payload["gaps"])
        task += (f"\n\nTHIS IS A REVISION. {payload.get('requested_by') or 'Themis'} REJECTED the test design: "
                 f"{payload.get('summary', '')}\n{gaps}\n"
                 f"Your previous CSV is on your branch — read it, close every gap above, and "
                 f"save + commit + push again (the open PR updates). Send ONLY the rows you change or "
                 f"add: the save keeps every other delivered row verbatim.")
        if "CSV DISPUTE:" in gaps:
            task += "\n" + DISPUTE_LAYER_NOTE
    disputes = [d for d in disputes if d not in (payload.get("gaps") or [])]
    if disputes:
        # rows Artemis's RUN showed to be wrong in themselves, carried across a design revision
        # (ONODE-32 r6: the dispute was in his summary, the next round ran the same wrong row)
        task += ("\n\nARTEMIS'S RUN DISPUTES THESE ROWS — each expectation contradicts the rule it "
                 "cites. Re-derive each from the contract (run its rules_code on the stored value) and "
                 "fix the row, or keep it and say in the PR why the run is wrong:\n"
                 + "\n".join(f"  - {d}" for d in disputes) + "\n" + DISPUTE_LAYER_NOTE)
    res = _run_resuming(run_athena_task, task, "Athena", key)
    blocked = _blocked_on_contract(res)
    if blocked:
        # Her honest exit: the contract itself stops a valid CSV (ONODE-29, 7 Nov 2026: a revision
        # moved B7–B13 to unit, five delivered rows cited only those, her Covers gate refused the
        # file and her amend-scope gate refused the edit). The author of the contract hears it —
        # once per card per process — instead of Themis re-reviewing the old CSV three times.
        n = _ATHENA_CONTRACT_REVISIONS.get(key, 0) + 1
        _ATHENA_CONTRACT_REVISIONS[key] = n
        if n > MAX_ATHENA_CONTRACT_REVISIONS:
            logger.error(f"⛔ {key}: the test designer is blocked on the contract again after a revision — "
                         f"stopping for a person: {blocked[:300]}")
            return []
        logger.warning(f"🔁 {key}: Athena is BLOCKED on the contract — design revision for Prometheus")
        return [make_event("design.requested", {
            "issue_key": key, "gaps": [blocked], "summary": "the test designer is blocked on the contract",
            "requested_by": "Athena's round (a2a.choreography)", "revision": payload.get("revision", 0)})]
    if _ok(res):
        return [make_event("testcsv.ready", {"issue_key": key,
                                             "revision": payload.get("revision", 0)})]
    if payload.get("advisor"):
        # An advisor round that did not finish never holds the card: gate 2 had APPROVED the file,
        # and it judges again whatever is on the branch now (her round may have saved a fix, or
        # nothing). The notes are not sent a second time.
        logger.warning(f"🗒️ {key}: the test designer's answer to the advisor did not finish — "
                       f"back to gate 2 with the file as it is: {str(res or '')[:200]}")
        return [make_event("testcsv.ready", {"issue_key": key, "revision": payload.get("revision", 0)})]
    return []


MAX_ATHENA_CONTRACT_REVISIONS = int(os.getenv("MAX_ATHENA_CONTRACT_REVISIONS", "1"))
_ATHENA_CONTRACT_REVISIONS: dict = {}


def _blocked_on_contract(result) -> str:
    """Athena's summary when she stopped because the CONTRACT (not her CSV) is the gap — the
    text after BLOCKED, "" otherwise. Matched on her words: BLOCKED + a contract gap / Prometheus."""
    text = str(result or "")
    if "BLOCKED" not in text:
        return ""
    low = text.lower()
    if "contract gap" not in low and "prometheus" not in low and "modifies.cases" not in low:
        return ""
    return text[text.index("BLOCKED"):][:1500].strip()


_LOCKFILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
              "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock")


def _ordered_patch(ws: str, base: str) -> str:
    """The patch the reviewer reads, SOURCE FIRST. The cap cuts from the end, and git orders files
    by path — a 600-line package-lock.json or a long test file used to fill the cap before the
    source, and gate 3 rejected ONODE-14 and ONODE-15 as "source hunks truncated, cannot verify"
    (a whole Hephaestus round each). Lockfiles stay in the --stat (the reviewer still sees they
    changed) but their hunks are machine output nobody reviews line by line."""
    names = [n.strip() for n in run_git_cmd(f"git diff --name-only {base}...HEAD", cwd=ws, timeout=30,
                                            check=False).splitlines() if n.strip()]
    try:
        from core.toolchain import active
        tc = active(workspace=ws, agent="Hephaestus")
    except Exception:  # noqa: BLE001
        tc = None

    def rank(path: str) -> int:
        if path.rsplit("/", 1)[-1] in _LOCKFILES:
            return 9
        kind = tc.classify(path) if tc else ""
        return {"source": 0, "test": 1}.get(kind, 2)
    parts = []
    for path in sorted(names, key=lambda p: (rank(p), p)):
        if rank(path) == 9:
            # the hunks stay out, but what they DO goes in: ONODE-80 (27 Nov 2026) was rejected twice
            # as "lockfile unverifiable" when the change was a dependency bump and nothing else
            try:
                from core.vuln_kb import lockfile_summary
                summary = lockfile_summary(ws, path, base)
            except Exception:  # noqa: BLE001 — the placeholder below still says it changed
                summary = ""
            parts.append(f"diff --git a/{path} b/{path}\n… (lockfile — hunks omitted, see --stat)\n"
                         + (summary + "\n" if summary else ""))
            continue
        parts.append(run_git_cmd(f'git diff {base}...HEAD -- "{path}"', cwd=ws, timeout=30, check=False))
    try:
        from core import vuln_kb
        if any(vuln_kb.is_lockfile(p) for p in names):
            stop, tell = vuln_kb.gate_text(vuln_kb.introduced(ws, base=base))
            parts.insert(0, "MACHINE-VERIFIED (vulnerability KB, every lockfile on the branch vs " + base + "): "
                         + (f"{len(stop)} version(s) the branch adds carry a published hole that a fixed release "
                            f"closes:\n  " + "\n  ".join(stop) if stop else
                            "no version the branch adds carries a published hole a fixed release closes")
                         + (f" ({len(tell)} told-only: dev tools / below the block severity / no fix)" if tell else "")
                         + "\n")
    except Exception:  # noqa: BLE001 — Hephaestus's DoD ran the same check; this only tells the reviewer
        pass
    return "\n".join(p for p in parts if p)


def _hephaestus_diff(key: str) -> str:
    """Best-effort: the diff Hephaestus just pushed (its feature branch vs the base branch).

    Read from Hephaestus's own workspace after it opens the PR — so the agent stays unchanged
    (it doesn't need to 'emit' a diff; we compute it from what it committed). Returns a
    --stat header + patch (capped), or '' if nothing to review."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    ws = settings.AGENT_WORKSPACE
    try:
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        # ONLY a freshly-fetched origin base is an honest diff base. The old fallback chain
        # (…, local main, master) burned us on SCRUM-37 round 2: the branch had NO commits, a
        # STALE local `main` from July made `main...HEAD` replay already-merged work, and gate 3
        # earnestly reviewed SCRUM-29's password validation as this card's change. A base that
        # can be months old is worse than no diff — no diff just skips the gate.
        run_git_cmd("git fetch origin", cwd=ws, timeout=60, check=False)
        for base in ("origin/main", "origin/master"):
            if not run_git_cmd(f"git rev-parse --verify {base}", cwd=ws, check=False).strip():
                continue
            stat = run_git_cmd(f"git diff --stat {base}...HEAD", cwd=ws, timeout=30, check=False).strip()
            if stat:
                patch = _ordered_patch(ws, base)
                changes = f"branch {branch} vs {base}:\n{stat}\n\n{patch}"
                if len(changes) > _DIFF_CAP:
                    changes = changes[:_DIFF_CAP] + "\n… (diff truncated)"
                return changes
        logger.warning(f"gate3: no diff found for {key} in {ws} (branch {branch}) — nothing to review")
        return ""
    except Exception as e:
        logger.warning(f"gate3: could not read Hephaestus diff for {key}: {e}")
        return ""


def _maintenance_only(key: str) -> bool:
    """A card whose whole deliverable is other cards' delivered tests (`modifies.cards`) and has no
    acceptance obligation of its own: there is no application code to write."""
    try:
        from core.tools.apollo_client import get_design_contract
        from core.amend_scope import cross_cards
        from core.test_obligations import obligations
        c = get_design_contract(key)
    except Exception:  # noqa: BLE001
        return False
    from core.amend_scope import is_maintenance_card
    return is_maintenance_card(c)


def _deliver_contract_branch(key: str, kind: str = "maintenance"):
    """No LLM: put the card's branch (the contract Prometheus pushed) up as a PR and hand it to gate 3.
    ONODE-38 (8 Nov 2026): a test-maintenance card was given to Hephaestus as "Implement ONODE-38";
    with every obligation at the unit layer his DoD made him write a 234-line app-repo test that
    re-implements the contract's oracle and tests it against itself. Nothing in the app changes;
    the only deliverable on the app side is the contract file reaching main. A measure-only card
    (`kind="measurement"`, 20 Nov 2026) is the same on the app side: its deliverable is a k6 run."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from core.tools.git_ops import create_pr, git_setup_workspace
    out = str(git_setup_workspace(key, agent_name="hephaestus", job_id="design"))
    if out.startswith("❌"):
        logger.error(f"📄 {key}: {kind} card — the contract branch could not be checked out: {out[:200]}")
        return []
    if kind == "measurement":
        title = f"{key}: design contract (measure-only card — no application change)"
        body = (f"{key} measures endpoints other cards delivered (the contract's `performance` budgets); "
                f"the application does not change. This PR carries the card's design contract; the QA "
                f"side writes and runs the k6 script on the perf stack. Opened by the chain, no agent round.")
    else:
        title = f"{key}: design contract (test-maintenance card — no application change)"
        body = (f"{key} amends other cards' delivered tests (`modifies.cards`); the application "
                f"does not change. This PR carries the card's design contract so it reaches main "
                f"with the cards it amends. Opened by the chain, no agent round.")
    pr = str(create_pr(title, body))
    logger.info(f"📄 {key}: {kind} card — contract PR, no Hephaestus round: {pr[:160]}")
    mode = settings.gate3_mode_for(key)
    diff = _hephaestus_diff(key)
    if mode not in ("advisory", "blocking", "auto") or not diff:
        return []
    return [make_event("code.ready", {"issue_key": key, "diff": diff, "mode": mode})]


def on_design_approved_hephaestus(event):
    key = _key(event)
    # Decided first, for every kind of card (24 Dec 2026, ONODE-97): a dispute round of a
    # test-maintenance card whose contract PR had merged went to _deliver_contract_branch, found the
    # branch 0 commits ahead of main, opened nothing and emitted nothing — Athena's corrected row sat
    # on QA main and Artemis never ran it.
    csv_only = _take_csv_only(key)
    if csv_only and not _APP_DEFECTS.get(key) and _card_code_merged(key):
        logger.info(f"⏭️ {key}: the round only corrected disputed CSV rows and the card's code is merged — "
                    f"no developer round; on to deploy/QA")
        return [make_event("code.merged", {"issue_key": key, "already_merged": True, "csv_only": True})]
    if _maintenance_only(key):
        return _deliver_contract_branch(key)
    if _measurement_only(key):
        return _deliver_contract_branch(key, kind="measurement")
    # The developer already FINISHED a round on this very contract (OLY-58, 29 Dec 2026): every
    # Athena-only revision — a gate-2 rejection, a person's --why on the test design — reaches
    # testcsv.approved and used to start him again. ONODE-106: a CSV-only round ran him for nothing
    # (gate 3 re-approved an unchanged diff); another ran him on a merged branch for 52 steps,
    # "no code written". Same contract + no app defect waiting = nothing for him to do.
    if not _APP_DEFECTS.get(key) and _dev_round_current(key):
        if _card_code_merged(key):
            logger.info(f"⏭️ {key}: the developer's last finished round delivered this very contract and the "
                        f"code is merged — no developer round; on to deploy/QA")
            return [make_event("code.merged", {"issue_key": key, "already_merged": True, "csv_only": True})]
        logger.info(f"⏭️ {key}: the developer's last finished round delivered this very contract; its PR "
                    f"waits for review/merge — no developer round")
        return []
    # A round that only corrected disputed CSV rows changes no code. ONODE-53 (9 Nov 2026): every
    # dispute-only Athena round still started a full Hephaestus LLM round. It re-read the card,
    # re-ran the tests, found nothing to change and ended with "nothing new to review". When the
    # card's code is already merged and no app defect waits for the developer, the shipped code
    # goes straight back to deploy and QA. Anything else (defects pending, code not merged yet)
    # runs him as before.
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from agents.hephaestus.agent import run_hephaestus_task
    # opens a PR; the chain intentionally pauses here until 'code.merged' (human/webhook)
    # "run the project's tests", not a runner's name: until 15 Nov 2026 this said "run pytest
    # (in-memory DB)" to every stack, and the record of what worked (core/worked) showed
    # `python -m pytest -q` failing on four ONODE cards of a Node repo and never once passing.
    task = (f"Implement {key}. Read the design contract via ask_apollo, code it, "
            f"run the project's tests, commit, push, open a PR.")
    defects = _APP_DEFECTS.pop(key, [])
    if defects:
        task += ("\n\nTHE QA RUN SHOWS THE DEPLOYED APP FAILS THESE ROWS (the rows are right):\n"
                 + "\n".join(f"  - {d}" for d in defects) + "\n" + APP_DEFECT_NOTE)
    res = _run_resuming(run_hephaestus_task, task, "Hephaestus", key)
    gap = _contract_gap_events(key, res)
    if gap is not None:
        return gap
    contested = _contested_events(key, res)
    if contested is not None:
        return contested
    if not _ok(res):
        # a failed round leaves no honest PR to review — firing gate 3 anyway made Themis judge
        # whatever the workspace happened to diff to (SCRUM-37 round 2) and muddied the verdict log
        logger.warning(f"gate3 skipped for {key}: Hephaestus round did not finish cleanly")
        return []
    _dev_round_done(key)

    # A round with NOTHING new for a card whose code already shipped (a test-design-only revision:
    # ONODE-35 r5, 8 Nov 2026 — the CSV retired two rows, the code was merged in r4) has no PR to
    # review and nothing to merge; without this the chain ended here and QA never ran on the
    # corrected design. The shipped code goes on to deploy and QA.
    if not _hephaestus_diff(key) and _card_code_merged(key):
        logger.info(f"🔁 {key}: nothing new to review and the card's code is already merged — on to deploy/QA")
        return [make_event("code.merged", {"issue_key": key, "already_merged": True})]

    # Gate #3 is opt-in. When enabled, hand the pushed diff to Themis for an automatic code
    # review; when off, the PR sits at the human circuit breaker exactly as before.
    mode = settings.gate3_mode_for(key)   # THEMIS_<PREFIX>_GATE3_MODE ทับค่ารวมได้
    if mode not in ("advisory", "blocking", "auto"):
        return []  # off (or unknown) → human review is the only gate
    diff = _hephaestus_diff(key)
    if not diff:
        return []  # nothing pushed to review → don't fire the gate on an empty change
    return [make_event("code.ready", {"issue_key": key, "diff": diff, "mode": mode})]


MAX_DEV_CONTRACT_GAPS = int(os.getenv("MAX_DEV_CONTRACT_GAPS", "1"))
_DEV_CONTRACT_GAPS: dict = {}


def _contract_gap_events(key: str, res):
    """The developer ended his round on a CONTRACT GAP (`CONTRACT GAP:` lines from Hephaestus's
    report_contract_gap: obligations a delivered test on origin/main pins the opposite of). The
    contract's author hears it as ONE design revision. None = no gap reported, the caller goes on.

    ONODE-69 (16 Nov 2026): the card removed code six delivered test files read and also said every
    delivered test passes unedited. The developer kept the old code, wrote the conflict into his
    summary, was refused by the Definition of Done three times, and the chain stopped with a
    half-done PR and nobody holding the question. One gap round per card per process: a second
    one means the revision did not resolve it, and a person reads that."""
    from core.contract_gap import clear_pending, parse_gaps, revision_request, set_pending
    gaps = parse_gaps(res)
    if not gaps:
        clear_pending(key)      # a developer round that ended without a gap: nothing is waiting
        return None
    # what the designer's revision is judged against (`revision.answers_developer_gap`) — kept even
    # when this is the second gap and a person takes over: their revision answers it too
    try:
        from core.contract_store import contract_from_git
        from core.test_obligations import obligations
        set_pending(key, gaps, {o.id: o.text for o in obligations(contract_from_git(key))})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"could not record {key}'s contract gap for the revision gate: {e}")
    n = _DEV_CONTRACT_GAPS.get(key, 0)
    if n >= MAX_DEV_CONTRACT_GAPS:
        logger.error(f"⛔ {key}: the developer reports a contract gap again after {n} revision(s) — "
                     f"stopping for a person: {gaps}")
        try:
            from core.tools.jira_ops import add_issue_comment
            add_issue_comment(key, "⛔ The developer reports that the design contract contradicts tests already "
                                   "delivered on main, for the second time after a design revision — a person "
                                   "decides:\n\n" + "\n".join(
                                       f"- {', '.join(g['ids'])}: {', '.join(g['tests'])} — {g['reason']}" for g in gaps))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"could not comment on {key}: {e}")
        return []
    _DEV_CONTRACT_GAPS[key] = n + 1
    logger.warning(f"↩️ {key}: the developer reports {len(gaps)} contract gap(s) against delivered tests — "
                   f"design revision for Prometheus ({n + 1}/{MAX_DEV_CONTRACT_GAPS})")
    return [make_event("design.requested", {
        "issue_key": key, "gaps": revision_request(key, gaps),
        "summary": "the developer is blocked: the contract asks for the opposite of what delivered tests assert",
        "requested_by": "the developer (report_contract_gap)", "revision": 0})]


MAX_DEFECT_CONTESTS = int(os.getenv("MAX_DEFECT_CONTESTS", "1"))
_DEFECT_CONTESTS: dict = {}


def _contested_events(key: str, res):
    """The developer CONTESTED app defects against the contract (`DEFECT CONTESTED:` lines from
    Hephaestus's contest_defect): each row goes to the test designer as a dispute — the door a row
    disputed by Artemis's run already uses. None = nothing contested, the caller goes on as before.

    ONODE-60 (16 Nov 2026): QA reported a defect that was the contract's own new rule; the
    developer said so in prose, the Definition of Done refused him three times and the chain
    stopped with nobody holding the row. A contest that changed no code makes the next round
    CSV-only (the developer is skipped once the corrected row is approved). When he also fixed
    other defects, the contested rows wait as disputes and his PR goes on to gate 3 (None).
    One contest round per card per process: the same row contested twice is two agents
    disagreeing about the contract, and a person reads that."""
    from core.amend_scope import contests_as_disputes, disputed_cases, parse_contests, record_disputed
    contests = parse_contests(res)
    if not contests:
        return None
    disputes = contests_as_disputes(contests, key)
    n = _DEFECT_CONTESTS.get(key, 0)
    if n >= MAX_DEFECT_CONTESTS:
        logger.error(f"⛔ {key}: the developer contests app defects again after {n} contest round(s) — "
                     f"QA and the developer read the contract differently; a person decides: {contests}")
        try:
            from core.tools.jira_ops import add_issue_comment
            add_issue_comment(key, "⛔ QA reports an app defect and the developer contests it against the contract "
                                   "for the second time — a person decides which reading is right:\n\n"
                                   + "\n".join(f"- {c}" for c in contests))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"could not comment on {key}: {e}")
        return []
    _DEFECT_CONTESTS[key] = n + 1
    record_disputed(disputed_cases("\n".join(disputes)))
    if "DEFECTS CONTESTED — no code change" not in str(res or ""):
        # he fixed some and contested others: the fix goes to gate 3, the contested rows wait
        _CSV_DISPUTES[key] = list(dict.fromkeys((_CSV_DISPUTES.get(key) or []) + disputes))
        _persist_disputes(key, _CSV_DISPUTES[key])
        logger.warning(f"↩️ {key}: {len(contests)} defect(s) contested, the rest fixed — the PR goes to review, "
                       f"the contested row(s) wait for the test designer")
        return None
    _mark_csv_only(key)     # the corrected row needs no developer round
    logger.warning(f"↩️ {key}: the developer contests {len(contests)} app defect(s) against the contract — "
                   f"to the test designer as disputes ({n + 1}/{MAX_DEFECT_CONTESTS})")
    return [make_event("design.approved", {
        "issue_key": key, "gaps": disputes,
        "summary": "the developer contests these app defects: the contract makes the app's behaviour correct",
        "requested_by": "the developer (contest_defect)", "revision": 0})]


def _card_code_merged(key: str) -> bool:
    """Has a Hephaestus PR for this card already been MERGED (any round's branch)?"""
    import subprocess
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    try:
        r = subprocess.run(["gh", "pr", "list", "--state", "merged", "--search",
                            f"head:feature/{key}-hephaestus", "--json", "headRefName", "-q",
                            ".[].headRefName"], cwd=settings.AGENT_WORKSPACE, capture_output=True,
                           text=True, timeout=30)
        return r.returncode == 0 and any(
            b.strip().startswith(f"feature/{key}-hephaestus") for b in (r.stdout or "").splitlines())
    except Exception:  # noqa: BLE001 — unknown = not merged: the chain stops as before
        return False


def _pr_merged(branch: str, cwd: str) -> bool:
    """Did the PR of `branch` land? `gh pr merge --delete-branch` exits NON-ZERO when the merge
    succeeded but the branch delete did not (GitHub answered 502 on the delete — ONODE-24,
    6 Nov 2026: PR #25 was merged and labelled, the chain logged "merge failed", never emitted
    code.merged, and quiesced with Hermes never started). The PR's own state is the fact."""
    import subprocess
    try:
        r = subprocess.run(["gh", "pr", "view", branch, "--json", "state", "-q", ".state"],
                           cwd=cwd, capture_output=True, text=True, timeout=30)
        return r.returncode == 0 and (r.stdout or "").strip().upper() == "MERGED"
    except Exception:  # noqa: BLE001
        return False


_MERGE_FAILURE: dict = {}      # key -> why the last auto-merge could not land (for the event)


def _resolve_contract_conflicts(ws: str, key: str, branch: str, base: str = "main") -> tuple:
    """Bring origin/<base> into the branch. A conflict in THIS card's own contract files
    (.olympus/contracts/<KEY>.*) resolves to the branch's version — a revision is newer than what
    main holds by construction. Any other conflict aborts the merge and is named: the coder's to
    resolve. (ok, note). ONODE-29 r6 (7 Nov 2026): gate 3 approved PR #35, GitHub said
    "merge conflicts" on ONODE-29.json/.md alone, and the chain paused for a person."""
    key = str(key or "").strip().upper()
    run_git_cmd(f"git fetch origin {base}", cwd=ws, check=False)
    out = str(run_git_cmd(f"git merge --no-edit origin/{base} 2>&1", cwd=ws, check=False) or "")
    conflicted = [f.strip() for f in str(run_git_cmd("git diff --name-only --diff-filter=U", cwd=ws, check=False) or "").splitlines() if f.strip()]
    if not conflicted and ("CONFLICT" in out or "Automatic merge failed" in out):
        run_git_cmd("git merge --abort", cwd=ws, check=False)
        return False, f"merge of origin/{base} failed: {out[:200]}"
    own = {f for f in conflicted if f.replace("\\", "/").startswith(f".olympus/contracts/{key}.")}
    if set(conflicted) - own:
        run_git_cmd("git merge --abort", cwd=ws, check=False)
        return False, (f"conflicts with origin/{base} outside the card's contract: "
                       f"{sorted(set(conflicted) - own)} — rebase the branch onto origin/{base} and resolve them")
    for f in sorted(own):
        run_git_cmd(f'git checkout --ours -- "{f}"', cwd=ws, check=False)
        run_git_cmd(f'git add -- "{f}"', cwd=ws, check=False)
    if own:
        run_git_cmd(f'git commit --no-edit -m "Merge origin/{base} into {branch} — the card\'s contract files keep the branch\'s newer version"',
                    cwd=ws, check=False)
    push = str(run_git_cmd("git push origin HEAD 2>&1", cwd=ws, check=False) or "")
    if "error:" in push.lower() or "rejected" in push.lower() or "fatal:" in push.lower():
        return False, f"push after merging origin/{base} failed: {push[:200]}"
    return True, (f"merged origin/{base} into {branch}" + (f" (contract files {sorted(own)} kept the branch's version)" if own else ""))


def _merge_hephaestus_pr(key: str) -> bool:
    """auto mode: merge the PR of Hephaestus's current feature branch (gh resolves the repo from
    the workspace's git remote). A merge GitHub refuses for conflicts is retried once after
    `_resolve_contract_conflicts`. Returns True when the merge landed."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    ws = settings.AGENT_WORKSPACE
    _MERGE_FAILURE.pop(key, None)
    try:
        import subprocess
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            logger.warning(f"gate3 auto: no feature branch to merge for {key} (on '{branch}')")
            return False
        _label_ai_merged(key)
        for attempt in (1, 2):
            r = subprocess.run(["gh", "pr", "merge", branch, "--merge", "--delete-branch"],
                              cwd=ws, capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                logger.info(f"🔀 gate3 auto: merged PR for {key} (branch {branch})" + (" after resolving conflicts" if attempt == 2 else ""))
                _refresh_hub_prs()
                return True
            if _pr_merged(branch, ws):   # the merge landed; only what came after it failed
                logger.warning(f"🔀 gate3 auto: merged PR for {key} (branch {branch}) — gh still exited "
                               f"non-zero: {(r.stderr or '').strip()[:200]}")
                return True
            err = (r.stderr or "")[:300]
            if attempt == 1 and "conflict" in err.lower():
                ok, note = _resolve_contract_conflicts(ws, key, branch)
                logger.warning(f"gate3 auto: {key} has merge conflicts — {note}")
                if ok:
                    continue
                _MERGE_FAILURE[key] = note
                return False
            logger.warning(f"gate3 auto: merge failed for {key}: {err}")
            _MERGE_FAILURE[key] = err.strip()
            return False
        return False
    except Exception as e:
        logger.warning(f"gate3 auto: merge error for {key}: {e}")
        _MERGE_FAILURE[key] = str(e)
        return False


def on_code_ready_review(event):
    """Tier-2 gate #3: Themis reviews Hephaestus's diff against the Design Contract.

    advisory → always emit code.reviewed carrying the verdict (non-blocking; the human still
               merges). blocking → APPROVE emits code.approved, REJECT emits code.rejected —
               the merge button stays with the human.
    auto     → APPROVE merges the PR itself and emits code.merged (the chain rolls straight on
               to Hermes/Artemis); REJECT emits code.rejected and the chain pauses for a human.
               (user decision 2026-07-29: full Claude-style review+merge, default OFF —
               THEMIS_GATE3_MODE=auto to enable.)"""
    key = _key(event)
    payload = event.get("payload", {})
    # entering the chain AT gate 3 (run_fullchain … code.ready) carries no diff — read the open
    # branch instead, so an existing PR can be re-reviewed without redoing the implementation
    diff = payload.get("diff") or _hephaestus_diff(key)
    mode = payload.get("mode", settings.gate3_mode_for(key))
    if not diff:
        logger.warning(f"gate3: nothing to review for {key} (no diff on the event or the branch)")
        return []
    # a PR exists and is being reviewed — whatever the verdict, that is where the card is now
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import advance_card
    advance_card(key, "review")

    # the repo's own declared gates (.olympus/gates.json) are a machine verdict: failing them is a
    # REJECT in every mode, whatever the LLM reviewer thinks of the diff
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from core.tools.repo_gates import run_repo_gates, format_gate_report, GATES_FILE
    gate_res = run_repo_gates(settings.AGENT_WORKSPACE)
    # OLY-51: the repo gates' own verdict on this diff, next to the reviewer's (core/gate_verdicts)
    from core import gate_verdicts as _gv
    if gate_res.get("declared"):
        _gv.record(key, "gate3", bool(gate_res.get("ok")), "code", check="repo-gates", blocking=True,
                   reasons=[r.get("name") for r in gate_res.get("results") or [] if r.get("status") == "failed"],
                   artifact=diff, mode=mode)

    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import review_code
    res = review_code(key, diff)
    approved = res.get("verdict", "").upper() == "APPROVE" or res.get("approved") is True
    if not gate_res["ok"]:
        approved = False
        res["gaps"] = [format_gate_report(gate_res)] + list(res.get("gaps") or [])
        res["summary"] = "repo gates FAILED (hard reject) — " + (res.get("summary") or "")
    elif not gate_res["declared"]:
        # รีโปที่ไม่ประกาศด่าน = REJECT (นโยบายผู้ใช้ 30 ต.ค. 2026) ไม่ใช่แค่หมายเหตุ
        #
        # "ผ่าน" ของด่านที่ไม่มีด่านให้รัน ไม่ใช่หลักฐานว่าอะไรถูกตรวจ และ verdict ของ gate3 คือ
        # **machine** verdict — ปล่อยให้มันพูดว่า approve โดยที่ไม่มีอะไรถูกตรวจ คือทำให้คำว่า
        # approve ของด่านนี้ไม่มีความหมายกับทุกรีโป ไม่ใช่แค่รีโปนี้ · ตอนนี้ gate3 เป็น advisory
        # (โพสต์ verdict ลง PR ไม่ merge เอง) reject จึงเป็น "ด่านไม่รับรองงานนี้" ไม่ใช่การหยุดสายพาน
        # — คนตัดสิน merge ยังเป็นคนเดิม
        approved = False
        res["gaps"] = list(res.get("gaps") or []) + [
            format_gate_report(gate_res),
            f"วิธีแก้: สร้าง {GATES_FILE} ใน repo นี้ ประกาศคำสั่งที่ต้อง exit 0 ก่อนปิดงาน "
            f'เช่น {{"gates": [{{"name": "pytest", "run": "python -m pytest tests -q"}}]}} '
            f"— repo เท่านั้นที่รู้ว่าอะไรคือด่านของตัวเอง Olympus เดาแทนไม่ได้",
        ]
        res["summary"] = ("repo ไม่ประกาศด่านของตัวเอง (reject) — " + (res.get("summary") or ""))
        logger.warning("gate3: %s — %s" % (key, format_gate_report(gate_res)))

    if mode == "auto" and approved:
        # a path the project reviews BEFORE merge (core/human_review.py, user 26 Dec 2026): the
        # database changes of ONODE-95 and ONODE-102 had run on every environment before anyone read them
        held_files = _human_hold(key)
        if held_files:
            from core import policy as _policy
            from core import guard_fires as _gf
            from core import human_review as _hr
            hmode = _policy.mode_for("review.human_paths", key)
            if hmode == "enforce":
                _gf.fired("review.human_paths", "block", agent="Themis", key=key)
                _comment_on_hephaestus_pr(key, _hr.comment(key, held_files, res.get("summary", "")))
                _label_pr(key, _hr.LABEL, "Gate 3 approved; a person reviews and merges")
                return [make_event("code.approved", {"issue_key": key,
                                                     "summary": f"gate3 APPROVE — held for a person (review.human_paths): "
                                                                f"{', '.join(held_files[:5])}"})]
            if hmode == "advisory":
                _gf.fired("review.human_paths", "advisory", agent="Themis", key=key)
                res["gaps"] = list(res.get("gaps") or []) + [
                    f"review.human_paths (advisory): this branch touches paths the project reviews "
                    f"before merge — read them now: {', '.join(held_files[:10])}"]

    if mode == "auto" and approved and _merge_is_release(key):
        # OLY-73: this project's merge IS its release (DecoLens: Vercel deploys main) — the PR's
        # head is deployed to QA, tested and attacked first; on_tests_passed_release merges it
        return _to_candidate(key, res, gate_res, int(payload.get("revision", 0)))

    if mode == "auto":
        # AI merges, a human reviews AFTER (user, 2 Nov 2026): the PR itself must say what was
        # checked and that nobody has looked yet — posted BEFORE the merge, so a merge that fails
        # or a reject still leaves the record where the reviewer will look
        _comment_on_hephaestus_pr(key, _merge_record_comment(key, approved, res, gate_res))
        if approved and _merge_hephaestus_pr(key):
            return [make_event("code.merged", {"issue_key": key,
                                               "summary": f"gate3 auto-merge: {res.get('summary', '')}"})]
        if approved:
            why = _MERGE_FAILURE.get(key, "")
            if "conflict" in why.lower():
                # conflicts the chain could not resolve itself (outside the card's contract) are
                # the coder's work: one revision with the files named, then a person
                return [make_event("code.rejected", {"issue_key": key, "gaps": [f"auto-merge failed: {why}"],
                                                     "summary": "approved, but the branch conflicts with origin/main",
                                                     "revision": int(payload.get("revision", 0))})]
            # review passed but the merge itself failed → surface as approved, human completes it
            return [make_event("code.approved", {"issue_key": key,
                                                 "summary": res.get("summary", "") +
                                                 f" (auto-merge FAILED — merge manually: {why[:160]})"})]
        return [make_event("code.rejected", {"issue_key": key,
                                             "gaps": res.get("gaps", []),
                                             "summary": res.get("summary", ""),
                                             "revision": int(payload.get("revision", 0))})]

    if mode == "blocking":
        if approved:
            return [make_event("code.approved", {"issue_key": key, "summary": res.get("summary", "")})]
        return [make_event("code.rejected", {"issue_key": key,
                                             "gaps": res.get("gaps", []),
                                             "summary": res.get("summary", ""),
                                             "revision": int(payload.get("revision", 0))})]
    # advisory: record the verdict but never gate the merge
    return [make_event("code.reviewed", {"issue_key": key,
                                         "verdict": "APPROVE" if approved else "REJECT",
                                         "gaps": res.get("gaps", []),
                                         "summary": res.get("summary", "")})]


def _merge_is_release(key: str) -> bool:
    from core import release
    return release.merge_is_release(key)


def _candidate_of(key: str) -> tuple:
    """(branch, head sha, origin/main sha) of Hephaestus's branch, freshly fetched."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    ws = settings.AGENT_WORKSPACE
    branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
    if not branch or branch in ("main", "master", "HEAD"):
        return "", "", ""
    from core.tools.git_ops import fetch_origin
    fetch_origin(ws)
    head = run_git_cmd(f"git rev-parse origin/{branch}", cwd=ws, check=False).strip()
    main = run_git_cmd("git rev-parse origin/main", cwd=ws, check=False).strip()
    return branch, head, main


def _bring_branch_up_to_date(key: str) -> str:
    """Merge origin/main into Hephaestus's branch and push, so the candidate is what main will be
    after the merge. '' on success (or nothing to do), else why not (a conflict is the coder's)."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    ws = settings.AGENT_WORKSPACE
    branch, head, main = _candidate_of(key)
    if not branch:
        return "no feature branch"
    import subprocess
    anc = subprocess.run(["git", "merge-base", "--is-ancestor", main, head], cwd=ws, capture_output=True)
    if anc.returncode == 0:
        return ""
    run_git_cmd(f"git checkout {branch}", cwd=ws, check=False)
    run_git_cmd(f"git reset --hard origin/{branch}", cwd=ws, check=False)
    r = subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=ws, capture_output=True, text=True)
    if r.returncode != 0:
        files = run_git_cmd("git diff --name-only --diff-filter=U", cwd=ws, check=False).split()
        subprocess.run(["git", "merge", "--abort"], cwd=ws, capture_output=True)
        return f"the branch conflicts with origin/main in {files[:8]} — merge origin/main and resolve them"
    out = run_git_cmd(f"git push origin {branch}", cwd=ws, check=False)
    if "rejected" in str(out).lower() or "error" in str(out).lower()[:200]:
        return f"could not push the updated branch: {str(out)[:200]}"
    return ""


def _to_candidate(key: str, res: dict, gate_res: dict, revision: int, retest: int = 0,
                  person: bool = False) -> list:
    """Gate 3 approved a merge-is-release card: bring its branch up to date with main, record the
    head as the candidate and hand it to Hermes (code.candidate). Nothing is merged here.
    A candidate that changes the database is held for a person first (`person` = they said go):
    its statements would run on the QA database before anything is merged, and a rejected
    candidate's schema cannot be taken back by the chain — a rollback is a person's command."""
    from core import release
    schema = [] if person else release.schema_changes(key)
    if schema:
        _comment_on_hephaestus_pr(key, release.schema_hold_comment(key, schema))
        _label_pr(key, "needs-human-review", "A candidate that changes the database waits for a person")
        logger.warning(f"🧪 {key}: the candidate changes the database — held for a person before QA")
        return [make_event("code.approved", {"issue_key": key,
                                             "summary": f"gate3 APPROVE — the candidate changes the database "
                                                        f"({len(schema)} statement(s)); a person starts its QA: "
                                                        f"python run_fullchain.py {key} code.candidate"})]
    why = _bring_branch_up_to_date(key)
    if why:
        return [make_event("code.rejected", {"issue_key": key, "gaps": [f"before QA: {why}"],
                                             "summary": "approved, but the branch cannot be brought up to date with main",
                                             "revision": revision})]
    branch, head, main = _candidate_of(key)
    if not head:
        return [make_event("code.approved", {"issue_key": key,
                                             "summary": "gate3 APPROVE — no pushed branch to test before merge; a person merges"})]
    release.record(key, branch, head, main, retest=retest)
    if res is not None:
        _comment_on_hephaestus_pr(key, _candidate_comment(key, res, gate_res, head))
    logger.info(f"🧪 {key}: merge is this project's release — {branch}@{head[:9]} goes to QA before any merge")
    return [make_event("code.candidate", {"issue_key": key, "branch": branch, "sha": head,
                                          "revision": revision, "retest": retest})]


def _restore_qa_main(key: str, why: str) -> str:
    """A rejected candidate leaves the QA stack: main goes back on it, and the record is closed
    (a later tests.passed of this card must not read as the candidate's)."""
    from core import release
    release.clear(key)
    settings.CURRENT_AGENT_NAME = "Hermes"
    try:
        from agents.hermes.agent import run_hermes_restore
        res = run_hermes_restore(key)
    except Exception as e:  # noqa: BLE001
        res = f"❌ QA not restored to main: {e}"
    (logger.info if _ok(res) else logger.error)(f"🧪 {key}: {why} — {res}")
    return res


def _candidate_comment(key: str, res: dict, gate_res: dict, sha: str) -> str:
    from core.tools.repo_gates import format_gate_report
    lines = [f"**🤖 Olympus gate 3: APPROVE → testing `{sha[:9]}` on QA before merging.**",
             "", "This project's merge is its release, so this PR is deployed to the QA stack, tested by "
                 "Artemis (and attacked by the red team when the project runs one per card) first. It is "
                 "merged only if that passes, and only this commit.", "",
             res.get("summary") or "(no summary)", "", "Machine checks:", f"- {format_gate_report(gate_res)}"]
    gaps = res.get("gaps") or []
    if gaps:
        lines += ["", "Gaps:"] + [f"- {g}" for g in gaps]
    return "\n".join(lines)


def on_code_candidate(event):
    """OLY-73: Hermes deploys the CANDIDATE (the approved PR's head, not merged) to the QA stack.
    A candidate that does not deploy is the developer's to fix — main and the live site are untouched."""
    key = _key(event)
    p = event.get("payload", {})
    if not p.get("sha"):
        # entered by a person (run_fullchain <KEY> code.candidate) after reading a held candidate
        out = _to_candidate(key, None, {}, int(p.get("revision", 0)), person=True)
        if not out or out[0]["type"] != "code.candidate":
            return out
        p = out[0]["payload"]
    settings.CURRENT_AGENT_NAME = "Hermes"
    from agents.hermes.agent import run_hermes_deploy
    res = run_hermes_deploy(key, ref={"branch": p.get("branch", ""), "sha": p.get("sha", "")})
    if _ok(res):
        return [make_event("deploy.done", {"issue_key": key, "env": "http://localhost:8001",
                                           "candidate": p.get("sha"), "branch": p.get("branch")})]
    logger.warning(f"🔴 {key}: the candidate {str(p.get('sha'))[:9]} did not deploy to QA — back to the developer")
    _restore_qa_main(key, "the candidate did not deploy")
    return [make_event("code.rejected", {"issue_key": key,
                                         "gaps": [f"The branch did not deploy to the QA stack (nothing was merged):\n"
                                                  f"{str(res or '').strip()[:1500]}"],
                                         "summary": "the candidate did not deploy to QA",
                                         "revision": int(p.get("revision", 0))})]


def _comment_on_hephaestus_pr(key: str, body: str) -> bool:
    """Post `body` on the PR of Hephaestus's current feature branch. Best-effort: a failed
    comment is logged, never raised — the verdict is still in the event log."""
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    ws = settings.AGENT_WORKSPACE
    try:
        import subprocess
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            logger.warning(f"gate3 comment: no feature branch to comment on for {key} (on '{branch}')")
            return False
        r = subprocess.run(["gh", "pr", "comment", branch, "--body-file", "-"], input=body,
                           cwd=ws, capture_output=True, text=True, encoding="utf-8", timeout=60)
        if r.returncode == 0:
            return True
        logger.warning(f"gate3 comment failed for {key}: {(r.stderr or '')[:300]}")
        return False
    except Exception as e:
        logger.warning(f"gate3 comment error for {key}: {e}")
        return False


AI_MERGED_LABEL = "ai-merged"


def _human_hold(key: str) -> list:
    """The files of Hephaestus's branch under the project's `review.human_paths` (core/human_review)."""
    try:
        from core import human_review
        prefixes = human_review.paths_for(key)
        if not prefixes:
            return []
        settings.CURRENT_AGENT_NAME = "Hephaestus"
        ws = settings.AGENT_WORKSPACE
        names = [n.strip() for n in str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=ws,
                                                    timeout=30, check=False) or "").splitlines() if n.strip()]
        return human_review.held(names, prefixes)
    except ValueError:
        raise   # a malformed review.human_paths is the team's to fix, loudly
    except Exception as e:  # noqa: BLE001
        logger.warning(f"gate3: could not read review.human_paths for {key}: {e}")
        return []


def _label_pr(key: str, label: str, description: str, agent: str = "Hephaestus") -> None:
    """Best-effort label on the PR of the agent's current feature branch."""
    settings.CURRENT_AGENT_NAME = agent
    ws = settings.AGENT_WORKSPACE
    try:
        import subprocess
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            return
        subprocess.run(["gh", "label", "create", label, "--color", "D93F0B", "--force",
                        "--description", description], cwd=ws, capture_output=True, text=True, timeout=60)
        subprocess.run(["gh", "pr", "edit", branch, "--add-label", label],
                       cwd=ws, capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"gate3: label {label} error for {key}: {e}")


def _merge_record_comment(key: str, approved: bool, res: dict, gate_res: dict) -> str:
    """The record a human reads when they come back to an auto-merged PR: what the machine
    checked, what Themis said, and what to do if it is wrong (a fix card, never an auto-revert)."""
    from core.tools.repo_gates import format_gate_report
    gaps = res.get("gaps") or []
    if approved:
        head = (f"**🤖 Olympus gate 3 (auto): APPROVE → merging.** Label `{AI_MERGED_LABEL}` = "
                f"not yet reviewed by a human.")
    else:
        head = "**🤖 Olympus gate 3 (auto): REJECT → not merged**, waiting for a human."
    lines = [head, "", res.get("summary") or "(no summary)", "",
             "Machine checks:", f"- {format_gate_report(gate_res)}",
             "- Hephaestus Definition of Done passed before this PR was opened"]
    if gaps:
        lines += ["", "Gaps:"] + [f"- {g}" for g in gaps]
    if approved:
        lines += ["", f"_Review after the fact: if something is wrong, open a fix card for {key} "
                      f"(or comment here) — the chain does not revert on its own. Remove the "
                      f"`{AI_MERGED_LABEL}` label once a human has looked._"]
    return "\n".join(lines)


def _refresh_hub_prs() -> None:
    """The home page's PR box reads logs/hub/github.json, which the KB sync round writes every 30
    min: DECO-86's three ai-merged PRs (2 Jan 2027) were missing from "waiting for you" for half an
    hour. An AI merge rewrites it at once, in its own process (gh is slow); failure changes nothing."""
    from core.gate_verdicts import _is_eval
    if os.getenv("HUB_REFRESH_ON_MERGE", "1") == "0" or _is_eval():
        return
    try:
        from core.detached import spawn
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spawn(["-m", "a2a.hub", "--github"], os.path.join(root, "logs", "hub", "refresh.log"), root)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"hub PR snapshot not refreshed: {e}")


def _label_ai_merged(key: str, agent: str = "Hephaestus") -> None:
    """Best-effort `ai-merged` label so a human finds every unreviewed AI merge in one filter."""
    settings.CURRENT_AGENT_NAME = agent
    ws = settings.AGENT_WORKSPACE
    try:
        import subprocess
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            return
        subprocess.run(["gh", "label", "create", AI_MERGED_LABEL, "--color", "5319E7", "--force",
                        "--description", "Merged by Olympus gate 3 (auto) - human review pending"],
                       cwd=ws, capture_output=True, text=True, timeout=60)
        subprocess.run(["gh", "pr", "edit", branch, "--add-label", AI_MERGED_LABEL],
                       cwd=ws, capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001 — the comment is the record; the label is a filter
        logger.warning(f"gate3 auto: label error for {key}: {e}")


def _verdict_comment(p: dict) -> str:
    gaps = p.get("gaps") or []
    lines = [f"**Themis gate 3 (advisory): {p.get('verdict', '?')}**", "", p.get("summary") or "(no summary)"]
    if gaps:
        lines += ["", "Gaps:"] + [f"- {g}" for g in gaps]
    lines += ["", "_Advisory only — Themis does not merge in this mode; the merge is a human's call._"]
    return "\n".join(lines)


def on_code_reviewed(event):
    """Advisory gate-3 verdict — posted on the PR and logged, never blocks the human merge.

    The comment is the point of advisory mode: whoever reviews the PR next morning should read
    Themis's reasons on the PR itself, not dig them out of the event log (SOB2 pilot, 2026-10-15)."""
    key = _key(event)
    p = event.get("payload", {})
    if p.get("verdict") == "APPROVE":
        logger.info(f"✅ code.reviewed for {key}: Themis APPROVES the diff (advisory) — {p.get('summary')}")
    else:
        logger.warning(f"⚠️ code.reviewed for {key}: Themis flags the diff (advisory, non-blocking): "
                       f"{p.get('summary')} | gaps={p.get('gaps')}")
    _comment_on_hephaestus_pr(key, _verdict_comment(p))
    return []


def on_code_approved(event):
    """Blocking gate-3 pass — the diff matches the contract; the human can merge with confidence."""
    logger.info(f"✅ code.approved for {_key(event)} — code verified by Themis (gate 3)")
    return []


GATE3_MAX_REVISIONS = int(os.getenv("GATE3_MAX_REVISIONS", "1"))


def on_code_rejected(event):
    """Gate-3 fail — hand the reviewer's gaps BACK to Hephaestus for one revision, then stop.

    Gate 1 has always worked this way (design.rejected re-runs Prometheus with the gaps), but
    gate 3 only logged: the reviewer named exactly what was missing and nobody was listening,
    so a round that was one small edit from passing ended as a dead branch and the next attempt
    started from zero (SCRUM-37 shipped correct code twice and stalled on 'these two contract
    examples have no test'). Bounded by GATE3_MAX_REVISIONS so a reviewer that keeps finding
    new objections cannot cycle forever — after that the human decides.

    'SAME branch' was a lie until 1 Nov 2026: each round's job_id names a new branch, so the
    three SCRUM-37 revision rounds each started from origin/main (logs/hephaestus/…0825-13*).
    git_setup_workspace now resumes the newest prior branch that is ahead of the base.
    """
    key = _key(event)
    p = event.get("payload", {})
    gaps = p.get("gaps") or []
    revision = int(p.get("revision", 0))
    logger.warning(f"⛔ code.rejected for {key}: {p.get('summary')} | gaps={gaps}")

    if revision >= GATE3_MAX_REVISIONS or not gaps:
        logger.info(f"gate3: no further auto-revision for {key} "
                    f"(revision {revision}/{GATE3_MAX_REVISIONS}) — over to a human")
        return []

    # A test-maintenance card's PR carries only its contract (no developer round wrote it): a
    # gate-3 gap is a gap in the CONTRACT, and the designer revises it — never Hephaestus, who
    # would have no code to write (ONODE-38, 8 Nov 2026).
    if _maintenance_only(key) or _measurement_only(key):
        n = _MAINT_GATE3_ROUNDS.get(key, 0)
        if n >= GATE3_MAX_REVISIONS:
            logger.info(f"gate3: maintenance card {key} rejected {n} time(s) — over to a human")
            return []
        _MAINT_GATE3_ROUNDS[key] = n + 1
        logger.warning(f"🔁 {key}: maintenance card rejected at gate 3 — back to Prometheus, not Hephaestus")
        return [make_event("design.requested", {
            "issue_key": key, "gaps": list(gaps),
            "summary": f"gate 3 rejected the contract PR: {p.get('summary', '')}",
            "requested_by": "Themis (gate 3)", "revision": revision + 1})]

    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from agents.hephaestus.agent import run_hephaestus_task
    listed = "\n".join(f"  - {g}" for g in gaps)
    res = _run_resuming(run_hephaestus_task,
        f"REVISION for {key}. Your branch is already open and its code is otherwise accepted — "
        f"git_setup_workspace will check that branch out again and list what is on it. "
        f"The reviewer asked for these specific fixes:\n{listed}\n\n"
        f"Make ONLY those changes on the SAME branch (do not restart the feature), run the project's tests, "
        f"commit and push to the existing PR. Judge every 'missing case' against the contract's "
        f"own worked_examples: cover the ones it lists, and if a cited value is NOT in the "
        f"contract, say so in your summary instead of inventing a test for it.", "Hephaestus", key)
    gap = _contract_gap_events(key, res)
    if gap is not None:
        return gap
    contested = _contested_events(key, res)
    if contested is not None:
        return contested
    if not _ok(res):
        logger.warning(f"gate3: revision round for {key} did not finish cleanly")
        return []

    mode = settings.gate3_mode_for(key)
    if mode not in ("advisory", "blocking", "auto"):
        return []
    diff = _hephaestus_diff(key)
    if not diff:
        return []
    return [make_event("code.ready", {"issue_key": key, "diff": diff, "mode": mode,
                                      "revision": revision + 1})]


def on_testcsv_ready_review(event):
    """Tier-2 gate #2: sync Athena's freshly-saved test CSV into the KB, then Themis judges
    its coverage against the contract (every boundary, error case, worked example exercised).

    The sync is the missing link: Athena writes a CSV + opens a PR, but the reviewer (and later
    Artemis) read TestCase nodes from Neo4j — so we ingest the CSV here (idempotent upsert +
    prune of stale cases) before reviewing, otherwise the gate always sees 'no test cases'."""
    key = _key(event)
    try:
        import os
        from tools.sync_test_pipeline import sync_test_pipeline
        # TEST_DESIGN_DIR is agent-scoped (= AGENT_WORKSPACE/test_designs); the CSV lives in
        # Athena's workspace, so resolve the path under Athena's identity, not the handler's.
        settings.CURRENT_AGENT_NAME = "Athena"
        csv_path = os.path.join(settings.TEST_DESIGN_DIR, f"{key}.csv")
        sres = sync_test_pipeline(key, csv_path)
        if sres.get("success"):
            logger.info(f"📥 synced test cases for {key}: {sres.get('message')}")
        else:
            logger.warning(f"test-case sync failed for {key}: {sres.get('error')} (path={csv_path})")
        # the other cards' CSVs this card amended (`modifies.cards`) are on the same branch and
        # their rows are what Artemis and the KB must now read (core/amend_scope, 6 Nov 2026)
        from core.amend_scope import cross_cards
        from core.tools.apollo_client import get_design_contract
        for ck in sorted(cross_cards(get_design_contract(key))):
            cp = os.path.join(settings.TEST_DESIGN_DIR, f"{ck}.csv")
            if os.path.isfile(cp):
                cres = sync_test_pipeline(ck, cp)
                logger.info(f"📥 synced amended test cases of {ck} (by {key}): "
                            f"{cres.get('message') if cres.get('success') else cres.get('error')}")
    except Exception as e:
        logger.warning(f"test-case sync errored for {key}: {e}")

    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import review_tests
    res = review_tests(key)
    if res.get("approved"):
        notes = _advisor_notes_due(key, res)
        if notes:
            return [make_event("design.approved", {
                "issue_key": key, "advisor": True, "gaps": notes,
                "summary": "gate 2 passed; its advisor questions these rows",
                "requested_by": "Themis's advisor (gate 2)",
                "revision": event.get("payload", {}).get("revision", 0)})]
        _advisor_settle(key)
        return [make_event("testcsv.approved", {"issue_key": key})]
    return [make_event("testcsv.rejected", {"issue_key": key,
                                            "gaps": res.get("gaps", []),
                                            "summary": res.get("summary", ""),
                                            "revision": event.get("payload", {}).get("revision", 0)})]


MAX_ADVISOR_ROUNDS = int(os.getenv("MAX_ADVISOR_ROUNDS", "1"))
_ADVISOR_ROUNDS: dict = {}


def _athena_csv(key: str) -> str:
    settings.CURRENT_AGENT_NAME = "Athena"
    path = os.path.join(settings.TEST_DESIGN_DIR, f"{key}.csv")
    settings.CURRENT_AGENT_NAME = "Themis"
    return path


def _advisor_notes_due(key: str, res: dict) -> list:
    """The advisor's row notes to send to the test designer NOW ([] = none, or not this time).

    Gate 2 has approved: every machine check passed. Its LLM half reads each row against the
    obligation it cites; a note that names a row goes to the designer ONCE per card per process
    (`review.rows_agree_with_contract`; a project sets it advisory to keep the notes in the log
    only). She fixes the row or keeps it and says why — and whatever her round does, gate 2 judges
    the file again, so a wrong note can cost one round and never a wrong CSV. Every note is kept
    with what became of its row (core/advisor_notes): a note that keeps being answered "the row is
    right" is a defect of the advisor, and that record is where it is read."""
    notes = [str(n) for n in (res.get("row_notes") or [])]
    if not notes:
        return []
    try:
        from core.policy import mode_for
        mode = mode_for("review.rows_agree_with_contract", key)
    except Exception:  # noqa: BLE001
        mode = "enforce"
    if mode != "enforce":
        logger.info(f"🗒️ {key}: gate 2's advisor questions {len(notes)} row(s) — policy {mode}: logged only")
        return []
    n = _ADVISOR_ROUNDS.get(key, 0)
    if n >= MAX_ADVISOR_ROUNDS:
        logger.info(f"🗒️ {key}: the advisor still questions {len(notes)} row(s) after the designer's answer — "
                    f"not sent again; the record keeps both sides: {notes[0][:160]}")
        return []
    _ADVISOR_ROUNDS[key] = n + 1
    from core.guard_fires import fired   # OLY-52
    fired("review.rows_agree_with_contract", "block", agent="Themis", key=key)
    try:
        from core import advisor_notes
        advisor_notes.record(key, notes, _athena_csv(key))
    except Exception as e:  # noqa: BLE001 — the record is for people; it never stops the round
        logger.warning(f"advisor notes of {key} could not be recorded: {e}")
    logger.warning(f"🗒️ {key}: gate 2 passed and its advisor questions {len(notes)} row(s) — to the test designer, once")
    return notes


def _advisor_settle(key: str) -> None:
    """The design passed gate 2 with nothing more to send: say what became of each noted row."""
    try:
        from core import advisor_notes
        done = advisor_notes.settle(key, _athena_csv(key))
        if done:
            logger.info(f"🗒️ {key}: advisor notes settled — " + ", ".join(f"{c} {o}" for c, o in done))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"advisor notes of {key} could not be settled: {e}")


def _merge_athena_csv_pr(key: str) -> str:
    """Merge Athena's test-design PR so the CSV actually reaches the QA repo's main.

    Artemis reads its cases from `test_designs/<TICKET>.csv` in ITS OWN checkout of main, so a
    CSV that stays on a branch does not exist as far as the run is concerned: SCRUM-37 piled up
    FIVE approved-but-unmerged CSV PRs while every deploy ended with Artemis correctly refusing
    to invent cases. Gate 2 already verified this artifact — leaving it unmerged is the same
    'review nobody acts on' gap gate 3 had. Returns a human-readable outcome.
    """
    import subprocess
    settings.CURRENT_AGENT_NAME = "Athena"
    ws = settings.AGENT_WORKSPACE
    try:
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            return f"no test-design branch to merge (on '{branch}')"
        r = subprocess.run(["gh", "pr", "merge", branch, "--merge", "--delete-branch"],
                           cwd=ws, capture_output=True, text=True, timeout=90)
        if r.returncode != 0 and not _pr_merged(branch, ws):   # see _pr_merged: a 502 on the
            return f"merge failed: {(r.stderr or '').strip()[:200]}"   # branch delete is not a failed merge
        # Artemis works from its own clone — refresh it so the CSV is on disk before it runs
        settings.CURRENT_AGENT_NAME = "Artemis"
        a_ws = settings.AGENT_WORKSPACE
        if os.path.isdir(a_ws):
            run_git_cmd("git fetch origin", cwd=a_ws, timeout=60, check=False)
            run_git_cmd("git checkout -B main origin/main", cwd=a_ws, timeout=60, check=False)
            run_git_cmd("git reset --hard origin/main", cwd=a_ws, timeout=60, check=False)
        return f"merged {branch} and refreshed Artemis's checkout"
    except Exception as e:
        return f"merge error: {e}"


def _csv_merge_at() -> str:
    """When an approved test design reaches QA main: 'code' (default) = when the card's CODE
    merges; 'approved' = at gate 2, as before OLY-56. Read through settings-free env on purpose:
    a person flips it for one run."""
    v = (os.getenv("CSV_MERGE_AT") or "code").strip().lower()
    return v if v in ("code", "approved") else "code"


def _merge_card_csv_prs(key: str) -> str:
    """Merge every OPEN test-design PR of THIS card (head `feature/<KEY>-Athena-*`), found by the
    card — Athena's workspace may be on another card's branch by the time the code merges (a
    person can take days to merge a PR that waits for them). Then refresh Artemis's checkout.

    OLY-56 (29 Dec 2026): the CSV used to merge at gate 2 while the app PR was still open. ONODE-106's
    rows reached QA main before its code did; every later fix of the card's OWN rows was then a
    'delivered row' the contract had to declare in modifies.cases — two extra design rounds for
    rows nobody had ever run. Held until the code merges, the card's rows are the card's work and a
    revision updates the open PR (git_setup_workspace resumes the branch)."""
    import json as _json
    import subprocess
    key = str(key or "").strip().upper()
    settings.CURRENT_AGENT_NAME = "Athena"
    ws = settings.AGENT_WORKSPACE
    if not os.path.isdir(ws):
        return "no Athena workspace — nothing to merge"
    try:
        r = subprocess.run(["gh", "pr", "list", "--state", "open", "--limit", "200",
                            "--json", "number,headRefName"], cwd=ws, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return f"open test-design PRs could not be listed: {(r.stderr or '').strip()[:200]}"
        prefix = f"feature/{key}-athena".lower()
        prs = sorted((p for p in _json.loads(r.stdout or "[]")
                      if str(p.get("headRefName") or "").lower().startswith(prefix)),
                     key=lambda p: int(p.get("number") or 0))
    except Exception as e:  # noqa: BLE001
        return f"open test-design PRs could not be listed: {e}"
    if not prs:
        return "no open test-design PR"
    done, failed = [], []
    for p in prs:
        num, branch = str(p["number"]), p["headRefName"]
        m = subprocess.run(["gh", "pr", "merge", num, "--merge", "--delete-branch"],
                           cwd=ws, capture_output=True, text=True, timeout=90)
        if m.returncode == 0 or _pr_merged(num, ws):     # a 502 on the branch delete is not a failed merge
            done.append(f"#{num}")
        else:
            failed.append(f"#{num} ({branch}): {(m.stderr or '').strip()[:160]}")
    if done:
        settings.CURRENT_AGENT_NAME = "Artemis"
        a_ws = settings.AGENT_WORKSPACE
        if os.path.isdir(a_ws):
            run_git_cmd("git fetch origin", cwd=a_ws, timeout=60, check=False)
            run_git_cmd("git checkout -B main origin/main", cwd=a_ws, timeout=60, check=False)
            run_git_cmd("git reset --hard origin/main", cwd=a_ws, timeout=60, check=False)
    out = (f"merged test-design PR {', '.join(done)} and refreshed Artemis's checkout" if done else "")
    if failed:
        out = (out + "; " if out else "") + "merge failed: " + "; ".join(failed)
    return out


def on_testcsv_approved(event):
    """Test design cleared review. Its PR is HELD until the card's code merges (OLY-56) —
    `_merge_card_csv_prs` at code.merged; `CSV_MERGE_AT=approved` merges here as before."""
    key = _key(event)
    if event.get("payload", {}).get("no_acceptance"):
        logger.info(f"✅ testcsv.approved for {key} — no acceptance obligations, no test design to publish")
        return []
    if _csv_merge_at() == "approved":
        outcome = _merge_athena_csv_pr(key)
    else:
        outcome = "the test-design PR stays open until the card's code merges (code.merged publishes it)"
    logger.info(f"✅ testcsv.approved for {key} — test coverage verified by Themis | {outcome}")
    return []


MAX_TEST_REVISIONS = int(os.getenv("MAX_TEST_REVISIONS", "2"))
_LAST_TEST_GAPS: dict = {}


def on_testcsv_rejected(event):
    """Send the gaps BACK to Athena — the same loop design and code rejections already have.

    Found by tools/aidlc_map.py the day the role files existed (1 Nov 2026): this was the one
    rejection that led nowhere. It logged the gaps and returned nothing, so a test design Themis
    turned down simply stopped the card, while a rejected design or diff went back to its author.
    Re-emits design.approved (its only handler is Athena's) with the gaps and a revision count,
    bounded by MAX_TEST_REVISIONS so a design the reviewer will never accept stops for a human.
    """
    key = _key(event)
    payload = event.get("payload", {})
    revision = int(payload.get("revision", 0)) + 1
    logger.warning(f"⛔ testcsv.rejected for {key} (revision {revision}): {payload.get('summary')} "
                   f"| gaps={payload.get('gaps')}")
    if revision > MAX_TEST_REVISIONS:
        logger.error(f"⛔ {key}: {MAX_TEST_REVISIONS} test-design revisions did not satisfy Themis — "
                     f"stopping. A human decides whether the CSV or the reviewer is wrong.")
        return []
    # the SAME gaps as last time: the gate, not the CSV, is what did not move (ONODE-29 r5 and r8
    # each spent three identical rounds on a gate bug) — a person reads it, not Athena again
    gaps_now = [str(g) for g in (payload.get("gaps") or [])]
    if gaps_now and _LAST_TEST_GAPS.get(key) == gaps_now:
        logger.error(f"⛔ {key}: gate 2 rejected with the IDENTICAL gaps twice — stopping for a person "
                     f"(the gate or the contract, not the CSV): {gaps_now[0][:200]}")
        return []
    _LAST_TEST_GAPS[key] = gaps_now
    return [make_event("design.approved", {"issue_key": key,
                                           "gaps": payload.get("gaps", []),
                                           "summary": payload.get("summary", ""),
                                           "revision": revision})]


def on_code_merged(event):
    key = _key(event)
    # the card's approved test design reaches QA main together with its code (OLY-56)
    if _csv_merge_at() == "code":
        logger.info(f"📋 {key}: test design — {_merge_card_csv_prs(key)}")
    if event.get("payload", {}).get("released"):
        # OLY-73: merged after QA passed on exactly this commit — the QA stack already runs it
        logger.info(f"🚀 {key}: released — QA already ran this commit; no second deploy")
        return []
    settings.CURRENT_AGENT_NAME = "Hermes"
    from agents.hermes.agent import run_hermes_deploy
    res = run_hermes_deploy(key)
    if _ok(res):
        env = "http://localhost:8001"
        return [make_event("deploy.done", {"issue_key": key, "env": env})]
    # A deploy that fails AFTER gate 3 merged the code is main broken for every card that follows,
    # exactly like tests.failed — and until 6 Nov 2026 the only trace was a log line (ONODE-23: the
    # smoke refused the merged code, the chain quiesced, nobody was told). Say so on the card, in
    # Hermes's own words. Nothing is reverted automatically.
    try:
        from core.tools.jira_ops import add_issue_comment
        add_issue_comment(key, "🔴 Deploy to the QA environment FAILED after this card was merged — "
                               "main may be broken for every card that follows.\n\n"
                               f"Hermes:\n{str(res or '').strip()[:1500] or '(no report)'}\n\n"
                               "Decide: a contract revision, a code fix (new card), or an environment "
                               "fix. Nothing was reverted automatically.")
        logger.warning(f"🔴 {key}: deploy failed — commented on the card")
    except Exception as e:  # noqa: BLE001
        logger.error(f"🔴 {key}: deploy failed and the card could not be told: {e}")
    return []


def on_deploy_done(event):
    from core.amend_scope import parse_red, revision_request
    key = _key(event)
    # a chain entered at deploy.done never passed code.merged: publish the card's held test design
    # before Artemis reads it from main (OLY-56; nothing open = nothing done). A CANDIDATE is not
    # merged code (OLY-73): its test design is published with the release, never before.
    from core import release as _release
    if _csv_merge_at() == "code" and not _release.pending(key):
        logger.info(f"📋 {key}: test design — {_merge_card_csv_prs(key)}")
    # no acceptance obligations → no card suite to write; the deploy still has to prove nothing
    # else broke: the QA repo's API regression, no LLM (core.ci.regression_now)
    if _no_qa_work(key):
        from core.ci import regression_now
        report = regression_now(key)
        passed = report.lstrip().startswith("Repo gates: PASSED")
        logger.info(f"🧪 {key}: no acceptance obligations — regression {'PASSED' if passed else 'FAILED'}")
        failed = {"issue_key": key, "summary": "no acceptance obligations; regression: " + report[:260]}
        if passed:
            return [make_event("tests.passed", failed)]
        # The red sits in other cards' delivered suites (this card has none). When it is one
        # behaviour this card changed — not the environment — amending those tests is this card's
        # work: the same cross-card revision an Artemis round's RED ELSEWHERE starts. ONODE-88
        # (20 Dec 2026): masking the plate turned 10 tests of 6 cards red and the chain just stopped.
        from core.amend_scope import (environment_red, failing_count, has_same_change,
                                      red_in_other_cards, stack_unresponsive)
        reds = red_in_other_cards(report, key, ())
        env = environment_red(reds, failing_count(report))
        if env and has_same_change(report):
            env = ""
        n = _CROSS_CARD_REVISIONS.get(key, 0)
        if reds and not env and not stack_unresponsive(report) and n < MAX_CROSS_CARD_REVISIONS:
            _CROSS_CARD_REVISIONS[key] = n + 1
            failed.update(cross_card_revision=n + 1, red_elsewhere=reds)
            logger.warning(f"🔁 {key}: regression red only in other cards' suites {reds} — design "
                           f"revision {n + 1}/{MAX_CROSS_CARD_REVISIONS} to declare modifies.cards")
            return [make_event("tests.failed", failed),
                    make_event("design.requested", {
                        "issue_key": key, "gaps": [revision_request(key, reds)],
                        "summary": "QA regression red in other cards' delivered suites after this card's merge",
                        "requested_by": "the QA regression (core/amend_scope)", "revision": 0})]
        if env:
            failed["summary"] += f"\n{env}"
        return [make_event("tests.failed", failed)]
    settings.CURRENT_AGENT_NAME = "Artemis"
    from agents.artemis.agent import run_artemis_task
    res = _run_resuming(run_artemis_task, f"Automate the test cases for ticket {key} against the deployed QA env.",
                        "Artemis", key)
    # `_ok` asks "does this look like an error?" — for a TEST result that is the wrong question.
    # A round that stopped without running (no CSV to work from) returns a calm sentence, and the
    # chain recorded tests.passed for a suite that never executed (SCRUM-37, 25 Aug). Green needs
    # evidence of a run, so anything that says it was blocked/skipped is a failure here.
    # the round's HEADLINE says whether it stopped — not a word anywhere in a long report.
    # ONODE-40 (8 Nov 2026): "## ONODE-40 — delivered ✅ … ONODE-40 has no test design CSV of its
    # own" (a test-maintenance card, PR opened) was read as the NO-CSV stop and recorded failed.
    _headline = next((ln for ln in str(res or "").splitlines() if ln.strip()), "")
    blocked = re.search(r"\bBLOCKED\b|\bSTOPPED\b|no test design CSV|never ran", _headline,
                        re.IGNORECASE)
    passed = _ok(res) and not blocked
    # Artemis's verified "nothing to publish" (latest run green, branch == origin/main) is a pass
    # whatever words the summary uses about the PR it could not open
    if str(res or "").lstrip().startswith("✅ NOTHING TO PUBLISH"):
        passed, blocked = True, None
    if blocked:
        logger.warning(f"⛔ {key}: Artemis did not run the suite — recording tests.failed, not a "
                       f"pass: {str(res)[:200]}")
    if passed:
        return [make_event("tests.passed", {"issue_key": key, "summary": str(res or "")[:300]})]
    # A red that sits entirely in OTHER cards' suites this branch never touched (Artemis's
    # `RED ELSEWHERE:` line, core/amend_scope) is this card's behaviour change breaking tests
    # that encode the old behaviour. Nobody works on a red main: the card's contract is revised
    # ONCE, automatically, to declare `modifies.cards` for them, and the card's own Athena and
    # Artemis amend those rows and tests in this card's round and PR (6 Nov 2026).
    failed = {"issue_key": key, "summary": str(res or "")[:300]}
    # The deployed screen does not follow its mockup (Artemis's `DESIGN MISMATCH:` line,
    # core/visual_review, 9 Nov 2026): the developer's to fix, with the differences and the mockup's
    # path as the gaps — once per card per process, then a person.
    from core.amend_scope import parse_design_mismatch
    mism = parse_design_mismatch(res)
    if mism:
        n = _DESIGN_MISMATCH_ROUNDS.get(key, 0)
        if n < MAX_DESIGN_MISMATCH_ROUNDS:
            _DESIGN_MISMATCH_ROUNDS[key] = n + 1
            from core.ui_contract import mockup_rel
            logger.warning(f"🎨 {key}: the deployed screen does not follow its mockup — back to the developer "
                           f"({n + 1}/{MAX_DESIGN_MISMATCH_ROUNDS})")
            return [make_event("tests.failed", dict(failed, design_mismatch=mism)),
                    make_event("code.rejected", {
                        "issue_key": key, "revision": 0,
                        "summary": "the deployed screen does not follow its design",
                        "gaps": mism + [f"Build each state as the mockup {mockup_rel(key)} draws it (its "
                                        f"<section data-state=…> blocks): the message boxes, the result card, the "
                                        f"colour roles from .olympus/design/tokens.css. The texts and testIDs are "
                                        f"already right — change the markup and styles, not the words.",
                                        # DECO-86 (2 Jan 2027): this round rebuilt a live home page to the
                                        # mockup and dropped its /brand and /guide links and its hero title
                                        "Never remove or reword a link, button or text the page already shows "
                                        "unless the card's contract asks for it, and never add a section the card "
                                        "does not ask for: where the mockup differs in CONTENT, the mockup is wrong "
                                        "for this card — match only its layout."]})]
        logger.error(f"⛔ {key}: the screen still does not follow its design after "
                     f"{MAX_DESIGN_MISMATCH_ROUNDS} round(s) — a person decides")
    # THIS card's app fails a row that is right (Artemis's `APP DEFECT:` lines, ONODE-53): the
    # developer's to fix. Alone → code.rejected now; with disputes → Athena goes first and the
    # defects ride the developer round that her testcsv.approved starts (_APP_DEFECTS).
    from core.amend_scope import parse_app_defects, parse_disputes as _pd
    defects = parse_app_defects(res)
    waiting = _CSV_DISPUTES.get(key) or []
    if defects and waiting:
        # a row the developer already contested (and whose dispute still waits) is the test
        # designer's now — reporting it to him again is the loop contest_defect was built to end
        from core.amend_scope import defect_cases, disputed_cases
        held = {(c, t) for c, ts in disputed_cases("\n".join(waiting)).items() for t in ts}
        defects = [d for d in defects if not (set(defect_cases(d)) & held)]
    if defects:
        failed["app_defects"] = defects
        n = _APP_DEFECT_ROUNDS.get(key, 0)
        if n >= MAX_APP_DEFECT_ROUNDS:
            logger.error(f"⛔ {key}: the app still fails its rows after {MAX_APP_DEFECT_ROUNDS} round(s) — a person decides")
            defects = []
        else:
            _APP_DEFECT_ROUNDS[key] = n + 1
    if defects and not _pd(res):
        logger.warning(f"🐞 {key}: the deployed app fails {len(defects)} correct row(s) — back to the developer")
        return [make_event("tests.failed", failed),
                make_event("code.rejected", {"issue_key": key, "revision": 0,
                                             "summary": "the deployed app fails rows that are right",
                                             "gaps": defects + [APP_DEFECT_NOTE]})]
    if defects:
        _APP_DEFECTS[key] = defects
    reds = parse_red(res)
    # A row Artemis's RUN disputes (dispute_test_row) goes back to Athena — through the cross-card
    # revision when there is one (the next Athena round reads _CSV_DISPUTES), else on its own.
    from core.amend_scope import parse_disputes
    disputes = list(dict.fromkeys(parse_disputes(res) + (_CSV_DISPUTES.get(key) or [])))
    if disputes:
        _CSV_DISPUTES[key] = disputes
        _persist_disputes(key, disputes)
        from core.amend_scope import disputed_cases, record_disputed
        record_disputed(disputed_cases("\n".join(disputes)))
        failed["csv_disputes"] = disputes
    # a dispute rides the cross-card revision only when one will actually run; when that revision
    # is spent (or there is none) the disputes go to Athena on their own — ONODE-35 r3 (8 Nov
    # 2026): a spent revision left three disputed rows with nobody to correct them
    revision_left = bool(reds) and _CROSS_CARD_REVISIONS.get(key, 0) < MAX_CROSS_CARD_REVISIONS
    if disputes and not revision_left:
        n = _CSV_DISPUTE_ROUNDS.get(key, 0)
        if n < MAX_CSV_DISPUTE_ROUNDS:
            _CSV_DISPUTE_ROUNDS[key] = n + 1
            _CSV_DISPUTES.pop(key, None)
            _persist_disputes(key, [])
            if not defects:
                _mark_csv_only(key)   # Hephaestus is skipped when this round's CSV is approved
            logger.warning(f"🔁 {key}: Artemis's run disputes {len(disputes)} CSV row(s) — back to Athena "
                           f"({n + 1}/{MAX_CSV_DISPUTE_ROUNDS})")
            return [make_event("tests.failed", failed),
                    make_event("design.approved", {
                        "issue_key": key, "gaps": disputes,
                        "summary": "the QA run shows these rows' own expectations are wrong",
                        "requested_by": "Artemis's run", "revision": 0})]
        logger.error(f"⛔ {key}: CSV rows still disputed after {MAX_CSV_DISPUTE_ROUNDS} round(s) — a person decides")
    if reds:
        n = _CROSS_CARD_REVISIONS.get(key, 0)
        if n < MAX_CROSS_CARD_REVISIONS:
            _CROSS_CARD_REVISIONS[key] = n + 1
            failed["cross_card_revision"] = n + 1
            failed["red_elsewhere"] = reds
            logger.warning(f"🔁 {key}: QA red only in other cards' suites {reds} — design revision "
                           f"{n + 1}/{MAX_CROSS_CARD_REVISIONS} to declare modifies.cards")
            return [make_event("tests.failed", failed),
                    make_event("design.requested", {
                        "issue_key": key, "gaps": [revision_request(key, reds)],
                        "summary": "QA red in other cards' delivered suites after this card's merge",
                        "requested_by": "Artemis's run (core/amend_scope)", "revision": 0})]
        logger.error(f"⛔ {key}: QA still red in other cards' suites {reds} after "
                     f"{MAX_CROSS_CARD_REVISIONS} cross-card revision(s) — a person decides")
    return [make_event("tests.failed", failed)]


MAX_APP_DEFECT_ROUNDS = int(os.getenv("MAX_APP_DEFECT_ROUNDS", "1"))
_APP_DEFECT_ROUNDS: dict = {}
_APP_DEFECTS: dict = {}   # defects waiting for the developer round Athena's testcsv.approved starts
APP_DEFECT_NOTE = ("These rows are right and the deployed app fails them on QA. Reproduce each in a test that "
                   "behaves like the real page or service (a hand-made fake DOM element that keeps textContent "
                   "and innerHTML apart hid ONODE-53's bug), see it red, fix the code, and push.\n"
                   "QA judged each row against the test design. If a rule of THIS card's contract says the app "
                   "is doing the right thing for a row (the row describes behaviour this card changed on purpose), "
                   "do not change the code and do not write a test to argue it: call "
                   "contest_defect(case_id, rule_id, reason) naming that rule's id, then task_complete. The row "
                   "goes to the test designer. A defect no rule of the contract excuses is yours to fix.")

MAX_DESIGN_MISMATCH_ROUNDS = int(os.getenv("MAX_DESIGN_MISMATCH_ROUNDS", "1"))
_DESIGN_MISMATCH_ROUNDS: dict = {}

# one automatic cross-card revision per card per process (the chain, the daemon): a second
# red-elsewhere after the amendment is a person's call, not another round
MAX_CROSS_CARD_REVISIONS = int(os.getenv("MAX_CROSS_CARD_REVISIONS", "1"))
_CROSS_CARD_REVISIONS: dict = {}
# rows Artemis's run disputed (CSV DISPUTE lines), waiting for the card's next Athena round; one
# dispute-only round back to Athena per card per process — a second is a person's call
MAX_CSV_DISPUTE_ROUNDS = int(os.getenv("MAX_CSV_DISPUTE_ROUNDS", "1"))
_CSV_DISPUTE_ROUNDS: dict = {}
_CSV_DISPUTES: dict = {}
_MAINT_GATE3_ROUNDS: dict = {}   # gate-3 rejections of a maintenance card's contract PR, per process


def _disputes_file() -> str:
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "csv_disputes.json")


def _dev_rounds_file() -> str:
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "dev_rounds.json")


def _contract_print(key: str):
    """A fingerprint of the card's published contract (None when it cannot be read)."""
    import hashlib
    import json
    try:
        from core.tools.apollo_client import get_design_contract
        c = get_design_contract(key)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(c, dict) or not c:
        return None
    return hashlib.sha1(json.dumps(c, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _dev_rounds() -> dict:
    import json
    try:
        path = _dev_rounds_file()
        return json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        return {}


def _dev_round_done(key: str) -> None:
    """Remember the contract the developer's FINISHED round delivered (persisted across processes)."""
    import json
    fp = _contract_print(key)
    if not fp:
        return
    data = _dev_rounds()
    data[key] = fp
    try:
        os.makedirs(os.path.dirname(_dev_rounds_file()), exist_ok=True)
        with open(_dev_rounds_file(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError as e:
        logger.warning(f"developer round of {key} not recorded: {e}")


def _dev_round_current(key: str) -> bool:
    """Did the developer's last finished round deliver the contract that is published NOW?
    Unknown (no record, contract unreadable) = no: he runs. HEPHAESTUS_SKIP_SAME_CONTRACT=0 = always run."""
    if os.getenv("HEPHAESTUS_SKIP_SAME_CONTRACT", "1") == "0":
        return False
    done = _dev_rounds().get(key)
    return bool(done) and done == _contract_print(key)


def _csv_only_file() -> str:
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "csv_only_rounds.json")


def _csv_only_rounds() -> dict:
    import json
    try:
        path = _csv_only_file()
        return json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        return {}


def _mark_csv_only(key: str) -> None:
    """This card's next Athena round only corrects disputed rows: no code changes. The mark is
    persisted so it outlives the process, like the disputes themselves."""
    import json
    data = _csv_only_rounds()
    data[key] = True
    try:
        os.makedirs(os.path.dirname(_csv_only_file()), exist_ok=True)
        with open(_csv_only_file(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError as e:
        logger.warning(f"csv-only mark for {key} not persisted: {e}")


def _take_csv_only(key: str) -> bool:
    """Read and clear the mark: it decides one developer hand-off, never two."""
    import json
    data = _csv_only_rounds()
    if not data.pop(key, None):
        return False
    try:
        with open(_csv_only_file(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    return True


def _persist_disputes(key: str, disputes) -> None:
    """Disputes outlive the chain process that heard them. ONODE-31 (8 Nov 2026): the run's
    disputes sat in memory, the chain stopped for a person, and the next chain started without
    them — Athena would have redone the round blind to the row the run had already shown wrong."""
    import json
    path = _disputes_file()
    try:
        data = json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        data = {}
    if disputes:
        data[key] = list(disputes)
    else:
        data.pop(key, None)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError as e:
        logger.warning(f"csv disputes not persisted: {e}")


def _pop_persisted_disputes(key: str) -> list:
    import json
    path = _disputes_file()
    try:
        data = json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        return []
    got = data.get(key) or []
    if got:
        _persist_disputes(key, [])
    return list(got)


def on_tests_failed(event):
    """QA red on a deployment whose code is already MERGED (gate 3 auto-merges before QA runs) —
    main itself may be broken. Nobody listened to this event: ONODE-15's breaker turned the whole
    API regression red on main, and the only trace was a log line. Now the card says so where
    people look (a Jira comment), with Artemis's own words. No automatic revert — a person or the
    next round decides whether the code, the tests or the environment is wrong."""
    key = _key(event)
    payload = event.get("payload", {})
    summary = str(payload.get("summary") or "").strip()
    nxt = ("Decide: a code fix (new card / revision), a test fix, or an "
           "environment fix. Nothing was reverted automatically.")
    if payload.get("cross_card_revision"):
        nxt = (f"The red is only in other cards' delivered suites ({payload.get('red_elsewhere')}), "
               f"so a design revision of THIS card was started automatically "
               f"(#{payload['cross_card_revision']}): its contract declares `modifies.cards` for "
               f"those tests and its own Athena and Artemis amend them in this card's PR. "
               f"Nothing was reverted.")
    try:
        from core.tools.jira_ops import add_issue_comment
        from core import release as _release
        if _release.pending(key):
            restored = _restore_qa_main(key, "QA red on the candidate")
            add_issue_comment(key, "🟠 QA is RED on this card's candidate (its PR, deployed to QA before "
                                   "any merge) — NOTHING was merged; main and the release are untouched.\n\n"
                                   f"Artemis:\n{summary[:1500] or '(no summary)'}\n\nQA stack: {restored}")
            return []
        add_issue_comment(key, "🔴 QA is RED on the deployed QA environment after this card was "
                               "merged — main may be broken for every card that follows.\n\n"
                               f"Artemis:\n{summary[:1500] or '(no summary)'}\n\n" + nxt)
        logger.warning(f"🔴 {key}: tests.failed — commented on the card")
    except Exception as e:  # noqa: BLE001
        logger.error(f"🔴 {key}: tests.failed and the card could not be told: {e}")
    return []


def _qa_pr_changes(ws: str) -> list:
    """[(status, path)] of Artemis's branch against a freshly fetched origin/main."""
    run_git_cmd("git fetch origin", cwd=ws, timeout=60, check=False)
    out = run_git_cmd("git diff --name-status origin/main...HEAD", cwd=ws, check=False) or ""
    changes = []
    for line in out.splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 2:
            changes.append((parts[0].strip(), parts[-1].strip().replace("\\", "/")))
    return changes


def _review_added_baselines(key: str, ws: str, added: list) -> dict:
    """The VLM review of every NEW baseline on the PR against its CSV row (core/visual_review).
    {"ok": bool, "lines": [...]} — unreviewed counts as NOT ok: an outage never approves."""
    from core import visual_review
    from agents.artemis.agent import _csv_expectations
    csv_path = os.path.join(ws, "test_designs", f"{key}.csv")
    expectations = _csv_expectations(csv_path) if os.path.isfile(csv_path) else {}
    verdicts = visual_review.review_baselines(ws, added, expectations)
    return {"ok": bool(verdicts) and all(v.get("ok") is True for v in verdicts),
            "lines": visual_review.report(verdicts)}


def _qa_pr_comment(ws: str, branch: str, body: str) -> None:
    import subprocess
    try:
        subprocess.run(["gh", "pr", "comment", branch, "--body", body], cwd=ws,
                       capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"qa merge: comment error: {e}")


def _merge_artemis_qa_pr(key: str) -> bool:
    """review.visual (6 Nov 2026): the QA PR (spec + proposed baselines) merges itself when the
    project's gate 3 is `auto`, the suite passed on the deployed code (tests.passed brought us
    here), every baseline on the PR is NEW (`A` — a modified one is a changed screen, a person's
    call: tools.visual_approve), and every new picture passed the VLM review against its row
    (shows what the row shows, hides what it hides). Anything else leaves the PR to a person with
    the reasons as a comment. Why: ONODE-24's baselines (13 + 7 + 13 pictures) waited on a person
    three times in a day; the user asked for AI merge with a human review after — and the only
    thing a person had caught in those pictures is now what the review checks."""
    mode = settings.gate3_mode_for(key)
    if mode != "auto":
        logger.info(f"qa merge: gate 3 mode is {mode} for {key} — the QA PR stays with a person")
        return False
    settings.CURRENT_AGENT_NAME = "Artemis"
    ws = settings.AGENT_WORKSPACE
    try:
        import subprocess
        branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=ws, check=False).strip()
        if not branch or branch in ("main", "master", "HEAD"):
            logger.info(f"qa merge: no QA branch to merge for {key} (on '{branch}')")
            return False
        # a round with nothing to publish opened no PR (ONODE-32 r11, 10 Nov 2026): say so, do not
        # report a failed merge or comment on a PR that does not exist
        pr = subprocess.run(["gh", "pr", "view", branch, "--json", "state", "-q", ".state"],
                            cwd=ws, capture_output=True, text=True, timeout=30)
        if pr.returncode != 0 and "no pull requests found" in (pr.stderr or "").lower():
            logger.info(f"qa merge: {key} opened no QA PR this round (nothing to publish) — nothing to merge")
            return False
        from core.visual import baseline_dirs
        bdirs = [d.rstrip("/") + "/" for d in baseline_dirs(ws)]
        changes = _qa_pr_changes(ws)
        baseline_changes = [(s, p) for s, p in changes if any(p.startswith(d) for d in bdirs)]
        modified = [p for s, p in baseline_changes if not s.startswith("A")]
        added = [p for s, p in baseline_changes if s.startswith("A")]
        if modified:
            body = (f"**🤖 Olympus (auto): not merged — {len(modified)} baseline(s) CHANGED:** "
                    + ", ".join(modified[:6]) + "\n\nA changed screen is a person's call: look at the "
                    "diff, then `python -m tools.visual_approve <qa_repo> --replace <name>`, or merge "
                    "if the new picture is right.")
            _qa_pr_comment(ws, branch, body)
            logger.warning(f"qa merge: {key} has modified baselines — a person decides")
            return False
        review = _review_added_baselines(key, ws, added) if added else {"ok": True, "lines": ["no new baseline on this PR"]}
        if not review["ok"]:
            body = ("**🤖 Olympus (auto): not merged — the screenshot review did not pass:**\n"
                    + "\n".join(f"- {ln}" for ln in review["lines"])
                    + "\n\nA person decides: a ⛔ picture contradicts its row (app or test wrong); a ⚠️ one could not be reviewed.")
            _qa_pr_comment(ws, branch, body)
            logger.warning(f"qa merge: {key} screenshot review not clean — a person decides")
            return False
        body = (f"**🤖 Olympus (auto): QA suite merged.** Label `{AI_MERGED_LABEL}` = not yet reviewed by a human.\n\n"
                "Machine checks:\n- the suite passed on the deployed, merged code (tests.passed)\n"
                "- spec fidelity to the CSV (tool.spec_fidelity / tool.flow_fidelity) passed before publishing\n"
                f"- baselines on this PR: {len(added)} new, 0 changed\n"
                + "\n".join(f"- {ln}" for ln in review["lines"])
                + f"\n\n_Review after the fact: a wrong picture → `python -m tools.visual_approve` or a fix card for {key}; "
                  f"remove the `{AI_MERGED_LABEL}` label once a human has looked._")
        _qa_pr_comment(ws, branch, body)
        _label_ai_merged(key, agent="Artemis")
        r = subprocess.run(["gh", "pr", "merge", branch, "--merge", "--delete-branch"],
                           cwd=ws, capture_output=True, text=True, timeout=60)
        if r.returncode == 0 or _pr_merged(branch, ws):
            logger.info(f"🔀 qa merge: merged Artemis's PR for {key} (branch {branch})")
            return True
        logger.warning(f"qa merge: merge failed for {key}: {(r.stderr or '')[:300]}")
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning(f"qa merge: error for {key}: {e}")
        return False


def _waits_for_release(event) -> bool:
    """OLY-73: QA passed on a CANDIDATE, not on merged code — the card is not delivered until
    on_tests_passed_release merges it (and says tests.passed again, `released`)."""
    if event.get("payload", {}).get("released"):
        return False
    from core import release
    return bool(release.pending(_key(event)))


BLOCK_MERGE_AT = os.getenv("RELEASE_BLOCK_MERGE_AT", "high")


def _blocks_merge(key: str, severity: str) -> bool:
    """A red-team finding on a candidate stops the merge at the project's security.block_merge_at
    (default high: critical + high); below it the merge goes ahead and Aegis opens a fix card."""
    from core import security_probe as sp
    from core.roles import declared_project
    sec = (declared_project(key) or {}).get("security") or {}
    line = str(sec.get("block_merge_at") or BLOCK_MERGE_AT).strip().lower()
    if line in ("off", "none", "false"):
        return False
    order = list(sp.SEVERITIES)
    sev = str(severity or "").strip().lower()
    return sev in order and line in order and order.index(sev) <= order.index(line)


def _pr_head(branch: str) -> str:
    """The commit GitHub would merge for `branch`'s PR ('' when it cannot be read — then the pushed
    branch head stands in)."""
    try:
        import subprocess
        r = subprocess.run(["gh", "pr", "view", branch, "--json", "headRefOid", "--jq", ".headRefOid"],
                           cwd=settings.AGENT_WORKSPACE, capture_output=True, text=True, timeout=60)
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _release_candidate(event):
    """OLY-73: QA passed on the candidate of a merge-is-release project. Attack it when the
    project's red team runs per card, check it is still what the merge would ship, then merge —
    only that commit — and say code.merged + tests.passed (`released`) for everything that follows."""
    if event.get("payload", {}).get("released"):
        return []
    key = _key(event)
    from core import release
    rec = release.pending(key)
    if not rec:
        return []
    events, red_done = [], False
    from core import security_probe as sp
    try:
        policy = sp.red_team_policy(key)
    except ValueError as e:
        logger.error(f"🔴 {key}: {e} — red team skipped")
        policy = {"mode": "off"}
    if policy.get("mode") == "per-card":
        red_done = True
        before = {f.get("id") for f in sp.load_findings()}
        gap = red_team_round(key, key, ARES_RUN_TOKEN_CAP, f"ares_{key}_candidate.log")
        new = [f for f in sp.load_findings() if f.get("id") not in before]
        if gap:
            _say_not_attacked(key, gap, 1)
        events += [make_event("security.finding", {"issue_key": key, "finding_id": f["id"],
                                                   "severity": f.get("severity")}) for f in new]
        blocking = [f for f in new if _blocks_merge(key, f.get("severity"))]
        if blocking:
            logger.warning(f"🔴 {key}: the red team broke the candidate ({[f['id'] for f in blocking]}) — not merged")
            _restore_qa_main(key, "the red team broke the candidate")
            return events + [make_event("code.rejected", {
                "issue_key": key, "revision": 0, "summary": "the red team broke the candidate before release",
                "gaps": [f"{f['id']} ({f.get('severity')}): {f.get('title') or f.get('summary') or ''} — "
                         f"replay: python -m tools.replay_finding {f['id']}" for f in blocking]})]
    branch, head, main = _candidate_of(key)
    why = release.why_not_mergeable(rec, main, _pr_head(rec["branch"]) or head)
    if why:
        n = int(rec.get("retest", 0))
        if n >= release.MAX_RETESTS:
            logger.error(f"⛔ {key}: {why} — tested {n + 1} time(s); a person merges")
            _comment_on_hephaestus_pr(key, f"**🤖 Olympus:** not merged — {why}. Tested {n + 1} time(s); "
                                           f"a person decides.")
            _restore_qa_main(key, "tested too many times without a stable main")
            return events
        logger.warning(f"🔁 {key}: {why} — testing again before the merge ({n + 1}/{release.MAX_RETESTS})")
        return events + _to_candidate(key, None, {}, 0, retest=n + 1)
    if not _merge_hephaestus_pr(key):
        return events + [make_event("code.approved", {"issue_key": key,
                                                      "summary": f"QA passed on {rec['sha'][:9]} but the merge failed "
                                                                 f"— merge manually: {_MERGE_FAILURE.get(key, '')[:160]}"})]
    release.clear(key)
    logger.info(f"🚀 {key}: released {rec['sha'][:9]} — merged after QA passed on it")
    summary = event.get("payload", {}).get("summary", "")
    return events + [make_event("code.merged", {"issue_key": key, "released": True, "sha": rec["sha"],
                                                "summary": "merged after QA passed on the candidate"}),
                     make_event("tests.passed", {"issue_key": key, "released": True, "red_team_done": red_done,
                                                 "summary": summary})]


def on_tests_passed_done(event):
    """QA green on the deployed, merged code = the card is delivered, and the board must say so.
    Themis records it (the chain's last verdict is Themis's). Before 5 Nov 2026 no handler moved
    a card: every delivered ONODE card sat at "To Do" and the KB mirrored the stale board.
    Since 6 Nov 2026 Themis also merges Artemis's QA PR here when the project's gate 3 is auto
    and every new baseline passed the screenshot review (_merge_artemis_qa_pr)."""
    if _waits_for_release(event):
        return _release_candidate(event)   # OLY-73: merge the tested candidate first
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import advance_card
    # A FIX card is done when its finding's replay is CLOSED, not when its own rows are green:
    # on_tests_passed_close_findings moves it (ONODE-68, 17 Nov 2026: 385/385, card Done, and the
    # hole it was opened for exactly as open as before).
    try:
        from core import security_probe as _sp
        waits = [f.get("id") for f in _sp.open_fix_findings(key)]
    except Exception:  # noqa: BLE001 — cannot read the findings: the board follows QA as before
        waits = []
    if waits:
        logger.info(f"📌 {key}: a fix card — Done waits for the replay of {', '.join(map(str, waits))}")
    else:
        advance_card(key, "done")
    _merge_artemis_qa_pr(key)
    from core.amend_scope import clear_disputed
    clear_disputed(key)   # green now: its rows are delivered again
    return []


# ── Red / blue team ──────────────────────────────────────────────────────────────────────────
# Ares and Aegis run as their OWN process, not in a handler thread: the run id and issue key are
# process-wide globals (core/agent_context), and both agents tag a fresh run when they start — in
# the chain's process that would re-tag every other agent's token rows mid-run. A child also gets
# its own RUN_TOKEN_CAP (the per-round budget the user asked for) and dies cleanly on a timeout.
ARES_RUN_TOKEN_CAP = int(os.getenv("ARES_RUN_TOKEN_CAP", "1000000"))
AEGIS_RUN_TOKEN_CAP = int(os.getenv("AEGIS_RUN_TOKEN_CAP", "600000"))
SECURITY_TIMEOUT_S = int(os.getenv("SECURITY_TIMEOUT_S", "3600"))


def run_agent_process(script: str, arg: str, token_cap: int, log_name: str, kind: str = None) -> int:
    """`python <script> <arg>` from the repo root with its own token cap; output → logs/security.
    `kind` = what an Ares round was asked to do (security_probe.ROUND_KINDS), written on its row."""
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log_dir = os.path.join(root, "logs", "security")
    os.makedirs(log_dir, exist_ok=True)
    env = dict(os.environ, RUN_TOKEN_CAP=str(token_cap), PYTHONIOENCODING="utf-8")
    if kind:
        env["ARES_ROUND_KIND"] = kind
    log_path = os.path.join(log_dir, log_name)
    with open(log_path, "w", encoding="utf-8", errors="replace") as out:
        try:
            r = subprocess.run([sys.executable, os.path.join(root, script), arg], cwd=root, env=env,
                               stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               timeout=SECURITY_TIMEOUT_S)
            return r.returncode
        except subprocess.TimeoutExpired:
            logger.error(f"⏱️ {script} {arg}: no answer in {SECURITY_TIMEOUT_S}s — killed ({log_path})")
            return -1


def on_tests_passed_ares(event):
    """The red team attacks a card once its functional tests pass on the deployed QA stack —
    after, not alongside: Artemis's suite and Ares's probes would share the database and the mock.
    Every NEW finding Ares records (each one already replayed) is handed to the blue team."""
    if _waits_for_release(event):
        return []
    if event.get("payload", {}).get("red_team_done"):
        return []   # OLY-73: the candidate was attacked before the merge
    key = _key(event)
    from core import security_probe as sp
    try:
        policy = sp.red_team_policy(key)
    except ValueError as e:
        logger.error(f"🔴 {key}: {e} — red team skipped")
        return []
    if policy["mode"] != "per-card":
        logger.info(f"🔴 {key}: red team is {policy['mode']} for this project — no per-card attack")
        return []
    before = {f.get("id") for f in sp.load_findings()}
    gap, tries = "", 1 + max(0, ARES_RETRIES)
    for attempt in range(1, tries + 1):
        gap = red_team_round(key, key, ARES_RUN_TOKEN_CAP,
                             f"ares_{key}.log" if attempt == 1 else f"ares_{key}_try{attempt}.log")
        if not gap:
            break
        logger.warning(f"🔴 {key}: the red team did NOT attack (try {attempt}/{tries}) — {gap}")
    new = [f for f in sp.load_findings() if f.get("id") not in before]
    if gap:
        _say_not_attacked(key, gap, tries)
    else:
        logger.info(f"🔴 {key}: red team round complete — {len(new)} new finding(s)")
    return [make_event("security.finding", {"issue_key": key, "finding_id": f["id"],
                                            "severity": f.get("severity")}) for f in new]


ARES_RETRIES = int(os.getenv("ARES_RETRIES", "1"))


def red_team_round(key: str, arg: str, token_cap: int, log_name: str, run=None, kind: str = "card") -> str:
    """One Ares process on `key`; returns "" when the round was an attack, else WHY it was not.

    The exit code and "no new row in the findings file" say nothing about whether anything was
    attacked: ONODE-58 (16 Nov 2026) stalled after one probe and this function's caller logged
    "Ares exited 0, 0 new finding(s)". The round's own record decides (security_probe.round_gap);
    a process that died before writing one is a gap too."""
    from core import security_probe as sp
    before = len(sp.rounds())
    rc = (run or run_agent_process)("run_ares.py", arg, token_cap, log_name, kind=kind)
    gap = sp.round_gap(sp.last_round(key, after=before))
    return f"{gap} (exit {rc}, logs/security/{log_name})" if gap else ""


def _say_not_attacked(key: str, gap: str, tries: int) -> None:
    """A card the red team could not attack says so where people look — never a silent "0 findings"."""
    logger.error(f"🔴 {key}: NOT RED-TEAMED after {tries} tr{'y' if tries == 1 else 'ies'} — {gap}")
    try:
        from core.tools.jira_ops import add_issue_comment
        add_issue_comment(key, (
            "🔴 The red team did NOT attack this card — this is not a clean security result.\n\n"
            f"Why: {gap}\n\nNothing was found because nothing (or too little) was tried. "
            f"Run it again once the cause is fixed: `python run_ares.py {key}`."))
    except Exception as e:  # noqa: BLE001 — the log line above stands
        logger.warning(f"could not comment on {key}: {e}")


def on_tests_passed_close_findings(event):
    """A fix card that passed QA has its finding REPLAYED — no LLM — and closed only on a CLOSED
    replay, through Aegis's own close_finding (the one door, `security.close_requires_replay`).

    Nobody did this: a finding sat in `fixing` after its fix card went Done (SEC-ONODE-23-1 and
    SEC-ONODE-29-1, 7 Nov 2026, were replayed and closed by hand). OPEN or INCONCLUSIVE is said on
    the fix card with the transcript; the finding stays as it is for Aegis or a person — a replay
    that is not CLOSED is never read as closed, and nothing here re-labels a step."""
    if _waits_for_release(event):
        return []
    key = _key(event)
    from core import security_probe as sp
    mine = [f for f in sp.load_findings()
            if str(f.get("fix_card") or "").upper() == key and f.get("status") not in ("closed", "false_positive")]
    if not mine:
        return []
    settings.CURRENT_AGENT_NAME = "Aegis"
    from agents.aegis.agent import close_finding
    still_open, closed = [], 0
    for f in mine:
        try:
            out = close_finding(f["id"], f"fix card {key} passed QA", card_delivered=True)
        except Exception as e:  # noqa: BLE001 — a replay that cannot run decides nothing
            out = f"[ERROR] the replay could not run: {e}"
        if out.startswith("[SUCCESS]"):
            closed += 1
            logger.info(f"🟢 {f['id']}: closed on a CLOSED replay after {key} passed QA")
            note = f"🟢 {f['id']} ปิดแล้ว / closed — the replay no longer shows the hole after this card passed QA."
        else:
            if "the replay is OPEN" in out:
                still_open.append((f, out))
            logger.warning(f"🛡️ {f['id']}: {key} passed QA but the replay is not CLOSED — left for Aegis / a person")
            note = (f"🛡️ {f['id']}: this card passed QA but the finding's replay is NOT CLOSED, so the finding "
                    f"stays open. An OPEN replay means the hole is still there. INCONCLUSIVE means some "
                    f"evidence steps still hold — often a step that only sets the scene (it holds before "
                    f"and after the fix) and should be marked `setup`; that is a person's call.")
        try:
            from core.tools.jira_ops import add_issue_comment
            add_issue_comment(key, f"{note}\n\n{out[:1800]}")
        except Exception as e:  # noqa: BLE001
            logger.error(f"🛡️ {f['id']}: the fix card could not be told: {e}")
    if closed == len(mine):
        # every finding this card exists for is closed on evidence: NOW the card is delivered
        settings.CURRENT_AGENT_NAME = "Themis"
        from agents.themis.agent import advance_card
        advance_card(key, "done")
        return []
    if not still_open:
        return []          # INCONCLUSIVE / could not run: a person reads the comment
    # OPEN after the fix shipped: the code did what the contract said and the hole is still there —
    # the CONTRACT aimed at something else. Its author hears it once, with the replay as the gap.
    n = _FIX_REPLAY_REVISIONS.get(key, 0)
    if n >= MAX_FIX_REPLAY_REVISIONS:
        logger.error(f"⛔ {key}: the finding's replay is still OPEN after {n} redesign(s) of the fix — a person decides")
        return []
    _FIX_REPLAY_REVISIONS[key] = n + 1
    from core import security_probe as _sp
    gaps = []
    for f, out in still_open:
        gaps.append(
            f"{f['id']} is STILL OPEN after this card's code was merged, deployed and passed QA: the replay's "
            f"evidence requests answer exactly as before the fix.\n{_sp.replay_brief(f)}\n"
            f"The contract did not aim at these requests. The red team's account of the hole: "
            f"{str(f.get('impact') or '')[:700]}\nReplay just now:\n{out[:900]}")
    gaps.append("Revise the contract (revise_design_contract) so that it states what THOSE requests answer after "
                "the fix — an error_contract entry and a worked example carrying what they send — and where the "
                "fix lives. What the contract already delivered stays (it shipped); append, do not rewrite.")
    logger.warning(f"🔁 {key}: fix shipped, replay still OPEN — design revision for Prometheus "
                   f"({n + 1}/{MAX_FIX_REPLAY_REVISIONS})")
    return [make_event("design.requested", {
        "issue_key": key, "gaps": gaps,
        "summary": "the fix shipped and the finding's replay still shows the hole",
        "requested_by": "the finding's replay (a2a.choreography)", "revision": 0})]


MAX_FIX_REPLAY_REVISIONS = int(os.getenv("MAX_FIX_REPLAY_REVISIONS", "1"))
_FIX_REPLAY_REVISIONS: dict = {}


def on_security_finding(event):
    """The blue team takes a fresh finding: triage, the layered defense, ONE fix card. The card
    starts its own design round only where the project says so (security.auto_fix) — otherwise a
    person reads it first; it is a new piece of work, not a continuation of this one."""
    payload = event.get("payload", {})
    fid, key = payload.get("finding_id"), _key(event)
    if not fid:
        return []
    from core import security_probe as sp
    run_agent_process("run_aegis.py", fid, AEGIS_RUN_TOKEN_CAP, f"aegis_{fid}.log")
    f = next((x for x in sp.load_findings() if x.get("id") == fid), {})
    card = f.get("fix_card")
    if not card:
        logger.warning(f"🛡️ {fid}: Aegis opened no fix card (see logs/security/aegis_{fid}.log)")
        t = f.get("triage") if isinstance(f.get("triage"), dict) else None
        if t and t.get("verdict") != "confirmed" and f.get("status") not in ("false_positive", "closed"):
            # the second check did not confirm it and nobody dismissed it: a person decides
            # (security.triage_facts) — say so where the person reads, on the attacked card
            try:
                from core.tools.jira_ops import add_issue_comment
                add_issue_comment(key, (
                    f"🛡️ Aegis's second check of {fid} ({f.get('title')}): {t.get('verdict')}.\n"
                    f"- who controls the input: {t.get('input_controller')}\n"
                    f"- what they could already do: {t.get('before')}\n"
                    f"- what the finding adds: {t.get('gain')}\n"
                    f"- whom it reaches: {t.get('blast_radius')} · preconditions: {t.get('preconditions')}\n"
                    f"- why: {t.get('reason')} ({t.get('evidence')})\n\n"
                    f"No fix card was opened. A person decides: "
                    f"`python -m tools.finding_decide {fid} --dismiss \"<reason>\"` or "
                    f"`python -m tools.finding_decide {fid} --uphold \"<reason>\"`."))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"🛡️ {fid}: could not comment the triage on {key}: {e}")
        return []
    try:
        auto, why = sp.auto_fix_decision(sp.red_team_policy(key), f)
    except ValueError as e:
        auto, why = False, str(e)
    logger.info(f"🛡️ {fid}: fix card {card} — {'design starts now' if auto else 'waits for a person'} ({why})")
    try:
        from core.tools.jira_ops import add_issue_comment
        add_issue_comment(card, (f"🛡️ Design starts on its own: {why}." if auto else
                                 f"🛡️ This fix card waits for a person: {why}. Start it with "
                                 f"`python run_fullchain.py {card}`."))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"🛡️ {card}: could not comment the auto_fix decision: {e}")
    if not auto:
        return []
    return [make_event("design.requested", {"issue_key": card, "finding_id": fid})]


# The legacy pilots keep the clone and epic their code was first ingested from: CodeNode ids are
# ABSOLUTE file paths, so reading PLRS from another clone would duplicate its whole graph. Every
# other project reads Apollo's own clone and binds its code to the project's EPIC
# (core.project_epic.code_epic) — until 12 Nov 2026 it was the card that merged it, and 782 ONODE
# nodes ended up belonging to up to 21 Story cards each.
_CODESYNC_LEGACY = {
    "PLRS": (r"D:\WorkSpace\Parking-Lot-Reservation-System_Hephaestus", "PLRS-1"),
    # SCRUM-32 (the old agent-platform epic) moved to OLY-1 on 11 Nov 2026; payment code is the
    # payment epic's. Every code-sync entry point used to default to "SCRUM-32" as well.
    "SCRUM": (r"D:\WorkSpace\payment_Hephaestus", "SCRUM-6"),
}


def _codesync_target(key: str):
    """(repo_path, epic) for a merged card's project, or None when the project registers no repo.

    Was a hand-kept table of two projects pointing at HEPHAESTUS's workspaces: ONODE (and every
    project after PLRS) never reached the code graph — 0 CodeNodes for olympus-node-demo after
    four merged cards (3 Nov 2026) — and the sync ran `git checkout main` in a workspace the
    developer may be working in. Now: any project with DEV_REPO_URL_<PREFIX> (the same rule that
    routes every agent), read from Apollo's OWN clone of it, which nobody else touches."""
    prefix = key.split("-")[0].upper() if "-" in key else ""
    if prefix in _CODESYNC_LEGACY:
        return _CODESYNC_LEGACY[prefix]
    from core.config import env_value
    from core.project_epic import is_retired
    if not prefix or not env_value(f"DEV_REPO_URL_{prefix}") or is_retired(prefix):
        return None
    from core.project_epic import code_epic
    # epic None = the project has no single epic: the caller says so and binds nothing
    return settings.workspace_for("Apollo", key), code_epic(prefix)


def _refresh_clone(repo_path: str, key: str) -> None:
    """Apollo's clone of the card's repo, at origin/main (cloned on first use)."""
    import subprocess
    from core.tools.git_ops import _get_auth_url
    if not os.path.isdir(os.path.join(repo_path, ".git")):
        os.makedirs(repo_path, exist_ok=True)
        url = _get_auth_url(settings.repo_url_for(key, "Apollo"))
        subprocess.run(["git", "clone", "--quiet", url, repo_path], capture_output=True, timeout=300)
    from core.tools.git_ops import fetch_origin
    fetch_origin(repo_path, "main")
    subprocess.run(["git", "-C", repo_path, "checkout", "--quiet", "-B", "main", "origin/main"],
                   capture_output=True, timeout=60)


def on_code_merged_autosync(event):
    """Merged code → Apollo KB, hands-free (user-approved idea 2026-07-27: sync-after-merge,
    event-driven). Runs in a daemon THREAD so Hermes's deploy isn't delayed."""
    key = _key(event)
    target = _codesync_target(key)
    if not target:
        return []
    repo_path, epic = target
    if not epic:
        from core.project_epic import epic_problem
        print(f"[autosync] {key}: code not synced — {epic_problem(key.split('-')[0])}", file=sys.stderr)
        return []

    def _sync():
        settings.CURRENT_AGENT_NAME = "Apollo"  # threading.local — set INSIDE the thread
        try:
            if key.split("-")[0].upper() in _CODESYNC_LEGACY:   # the old behaviour, unchanged
                import subprocess
                subprocess.run(["git", "-C", repo_path, "checkout", "main"], capture_output=True, timeout=30)
                subprocess.run(["git", "-C", repo_path, "pull"], capture_output=True, timeout=60)
            else:
                _refresh_clone(repo_path, key)
            from tools.sync_code_pipeline import run_recent_code_sync
            print(f"[autosync] {run_recent_code_sync(repo_path=repo_path, hours=24, epic_key=epic)}",
                  file=sys.stderr)
        except Exception as e:
            print(f"[autosync] failed (non-fatal): {e}", file=sys.stderr)

    threading.Thread(target=_sync, name=f"codesync-{key}", daemon=True).start()
    return []


CHOREOGRAPHY = {
    "design.requested": [on_design_requested],
    "design.ready": [on_design_ready_review],                         # Themis gate #1 (design)
    "ui.requested": [on_ui_requested],                                # Iris: ui section + mockup
    # SERIALIZED (was parallel): one A100 can't hold the 72b and coder:32b resident together
    # (57+32GB > 80GB) — running Athena(72b) and Hephaestus(coder) concurrently forced both models
    # hot, wedged the ollama scheduler, and 524'd whoever queued second (killed PLRS-14 r1/r2).
    # Sequential = same total GPU-seconds, full GPU per phase, and 49k ctx stays affordable.
    "design.approved": [on_design_approved_athena],
    "design.rejected": [on_design_rejected],
    "testcsv.ready": [on_testcsv_ready_review],                       # Themis gate #2 (tests)
    "testcsv.approved": [on_testcsv_approved, on_design_approved_hephaestus],
    "testcsv.rejected": [on_testcsv_rejected],
    "code.ready": [on_code_ready_review],                             # Themis gate #3 (code, opt-in)
    "code.reviewed": [on_code_reviewed],
    "code.approved": [on_code_approved],
    "code.rejected": [on_code_rejected],
    "code.candidate": [on_code_candidate],                           # Hermes: the PR to QA before merge (OLY-73)
    "code.merged": [on_code_merged, on_code_merged_autosync],
    "deploy.done": [on_deploy_done],
    "tests.failed": [on_tests_failed],                                # Themis: red after merge
    "tests.passed": [on_tests_passed_done, on_tests_passed_ares, on_tests_passed_close_findings],     # Themis: card Done · red team
    "security.finding": [on_security_finding],                        # blue team
}


def register_all(bus):
    for event_type, handlers in CHOREOGRAPHY.items():
        for h in handlers:
            bus.subscribe(event_type, h)
    logger.info(f"registered choreography for {list(CHOREOGRAPHY)}")
