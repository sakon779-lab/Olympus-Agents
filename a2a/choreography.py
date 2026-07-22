"""A2A choreography — which agent reacts to which event.

This is the pipeline expressed as events instead of a script. Each handler wraps an
agent's run function, sets its identity, and RETURNS the follow-up event(s) it produced —
so the chain drives itself:

    design.requested → Prometheus → design.ready
    design.ready     → Hephaestus (code→PR) + Athena (test CSV → testcsv.ready)
    code.merged      → Hermes (deploy)       → deploy.done
    deploy.done      → Artemis (gated tests) → tests.passed / tests.failed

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


def on_design_ready_athena(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Athena"
    from agents.athena.agent import run_athena_task
    res = run_athena_task(f"Design test cases for {key}. Read the design contract via ask_apollo, "
                          f"derive expected values with rules-as-code, then save/commit/push/PR.")
    if _ok(res):
        return [make_event("testcsv.ready", {"issue_key": key})]
    return []


def on_design_ready_hephaestus(event):
    key = _key(event)
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    from agents.hephaestus.agent import run_hephaestus_task
    # opens a PR; the chain intentionally pauses here until 'code.merged' (human/webhook)
    run_hephaestus_task(f"Implement {key}. Read the design contract via ask_apollo, code it, "
                        f"run pytest (in-memory DB), commit, push, open a PR.")
    return []  # no auto follow-up — PR review is the human circuit breaker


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
    "design.ready": [on_design_ready_athena, on_design_ready_hephaestus],
    "code.merged": [on_code_merged],
    "deploy.done": [on_deploy_done],
}


def register_all(bus):
    for event_type, handlers in CHOREOGRAPHY.items():
        for h in handlers:
            bus.subscribe(event_type, h)
    logger.info(f"registered choreography for {list(CHOREOGRAPHY)}")
