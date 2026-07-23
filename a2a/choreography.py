"""A2A choreography — which agent reacts to which event.

This is the pipeline expressed as events instead of a script. Each handler wraps an
agent's run function, sets its identity, and RETURNS the follow-up event(s) it produced —
so the chain drives itself:

    design.requested → Prometheus → design.ready
    design.ready     → Themis (tier-2 gate #1: design) → design.approved | design.rejected
    design.approved  → Hephaestus (code→PR) + Athena (test CSV → testcsv.ready)
    testcsv.ready    → Themis (tier-2 gate #2: tests) → testcsv.approved | testcsv.rejected
    code.merged      → Hermes (deploy)       → deploy.done
    deploy.done      → Artemis (gated tests) → tests.passed / tests.failed

Themis reviews at two auto-gates (design, tests); its third capability — code review —
is on-demand (needs the diff) and isn't wired into the event chain.

Human stays at the PR-merge boundary (the circuit breaker): Hephaestus opens a PR and the
chain pauses until 'code.merged' is emitted (by a webhook or a person). Everything else
flows automatically.
"""
import logging
from core.config import settings
from a2a.bus import make_event

logger = logging.getLogger("A2A.choreography")


def _ok(result: str) -> bool:
    r = (result or "").strip()
    return not r.startswith(("Error", "Failed", "❌", "⛔"))


def _key(event: dict) -> str:
    return event.get("payload", {}).get("issue_key", "")


# --- handlers -------------------------------------------------------------

def on_design_requested(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Prometheus"
    from agents.prometheus.agent import run_prometheus_task
    res = run_prometheus_task(f"Design the technical Design Contract for Jira Ticket: {key}")
    if _ok(res):
        return [make_event("design.ready", {"issue_key": key})]
    return []


def on_design_ready_review(event):
    """Tier-2 gate: Themis judges the Design Contract before any build work starts.
    APPROVE -> design.approved (fans out to Athena + Hephaestus); REJECT -> design.rejected."""
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import review_design
    res = review_design(key)
    if res.get("approved"):
        return [make_event("design.approved", {"issue_key": key})]
    return [make_event("design.rejected", {"issue_key": key,
                                           "gaps": res.get("gaps", []),
                                           "summary": res.get("summary", "")})]


def on_design_rejected(event):
    """A rejected design dead-ends here with its reasons surfaced (never silently dropped).
    Sending it back to Prometheus for a revision is the obvious next iteration."""
    key = _key(event)
    payload = event.get("payload", {})
    logger.warning(f"⛔ design.rejected for {key}: {payload.get('summary')} | gaps={payload.get('gaps')}")
    return []


def on_design_approved_athena(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Athena"
    from agents.athena.agent import run_athena_task
    res = run_athena_task(f"Design test cases for {key}. Read the design contract via ask_apollo, "
                          f"derive expected values with rules-as-code, then save/commit/push/PR.")
    if _ok(res):
        return [make_event("testcsv.ready", {"issue_key": key})]
    return []


def on_design_approved_hephaestus(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from agents.hephaestus.agent import run_hephaestus_task
    # opens a PR; the chain intentionally pauses here until 'code.merged' (human/webhook)
    run_hephaestus_task(f"Implement {key}. Read the design contract via ask_apollo, code it, "
                        f"run pytest (in-memory DB), commit, push, open a PR.")
    return []  # no auto follow-up — PR review is the human circuit breaker


def on_testcsv_ready_review(event):
    """Tier-2 gate #2: Themis judges Athena's test cases against the contract's coverage
    (every boundary, error case, and worked example exercised)."""
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import review_tests
    res = review_tests(key)
    if res.get("approved"):
        return [make_event("testcsv.approved", {"issue_key": key})]
    return [make_event("testcsv.rejected", {"issue_key": key,
                                            "gaps": res.get("gaps", []),
                                            "summary": res.get("summary", "")})]


def on_testcsv_approved(event):
    """Test design cleared review — the QA-design branch is verified."""
    logger.info(f"✅ testcsv.approved for {_key(event)} — test coverage verified by Themis")
    return []


def on_testcsv_rejected(event):
    """Inadequate test coverage — gaps surfaced (Athena should add the missing cases)."""
    key = _key(event)
    payload = event.get("payload", {})
    logger.warning(f"⛔ testcsv.rejected for {key}: {payload.get('summary')} | gaps={payload.get('gaps')}")
    return []


def on_code_merged(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Hermes"
    from agents.hermes.agent import run_hermes_deploy
    res = run_hermes_deploy(key)
    if _ok(res):
        env = "http://localhost:8001"
        return [make_event("deploy.done", {"issue_key": key, "env": env})]
    return []  # failed deploys are surfaced by Hermes (self-heal) and dead-lettered by the bus


def on_deploy_done(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Artemis"
    from agents.artemis.agent import run_artemis_task
    res = run_artemis_task(f"Automate the test cases for ticket {key} against the deployed QA env.")
    evt = "tests.passed" if _ok(res) else "tests.failed"
    return [make_event(evt, {"issue_key": key})]


CHOREOGRAPHY = {
    "design.requested": [on_design_requested],
    "design.ready": [on_design_ready_review],                         # Themis gate #1 (design)
    "design.approved": [on_design_approved_athena, on_design_approved_hephaestus],
    "design.rejected": [on_design_rejected],
    "testcsv.ready": [on_testcsv_ready_review],                       # Themis gate #2 (tests)
    "testcsv.approved": [on_testcsv_approved],
    "testcsv.rejected": [on_testcsv_rejected],
    "code.merged": [on_code_merged],
    "deploy.done": [on_deploy_done],
}


def register_all(bus):
    for event_type, handlers in CHOREOGRAPHY.items():
        for h in handlers:
            bus.subscribe(event_type, h)
    logger.info(f"registered choreography for {list(CHOREOGRAPHY)}")
