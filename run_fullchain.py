"""Drive the full A2A chain on the host, feeding the containerized /monitor.

The Docker gateway is the dashboard (choreography OFF, reads Redis). This script is the
engine: it registers the choreography and runs the agents here on the host (where Ollama,
git, and docker live), writing every event to the SAME Redis the gateway reads — so
http://localhost:8100/monitor lights up live as the chain drives itself.

    python run_fullchain.py SCRUM-37                    # full chain (from Prometheus)
    python run_fullchain.py SCRUM-37 design.approved   # resume: skip Prometheus+Themis, run Athena+Hephaestus

The optional 2nd arg is the ENTRY EVENT — where to start the chain. Resuming only works
when the artifacts the later stages read already exist (e.g. design.approved needs the
Design Contract already published in Apollo). Default = design.requested (full run).

The chain runs until it quiesces (pauses at the PR-merge circuit breaker, or finishes),
then exits.
"""
import sys
import os
import time
import threading
import core.network_fix

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.append(os.getcwd())

# share the container's durable Redis so /monitor shows this run
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ["A2A_CHOREOGRAPHY"] = "on"

from a2a.bus import BUS, make_event
from a2a.choreography import register_all

# where the chain can be entered — each maps to the event that kicks off that stage.
# Resuming assumes the artifacts earlier stages produce already exist (see module docstring).
ENTRY_POINTS = {
    "design.requested",  # full: Prometheus → Themis(gate1) → {Athena, Hephaestus} → …
    "design.approved",   # skip Prometheus+Themis: Athena+Hephaestus on the published contract
    "testcsv.ready",     # re-run Themis gate2 against the existing test CSV
    "code.ready",        # re-review an EXISTING branch at gate 3 (no rework)
    "code.merged",       # skip to Hermes (deploy QA)
    "deploy.done",       # skip to Artemis (run tests)
}

if __name__ == "__main__":
    key = sys.argv[1] if len(sys.argv) > 1 else "SCRUM-37"
    entry = sys.argv[2] if len(sys.argv) > 2 else "design.requested"
    if entry not in ENTRY_POINTS:
        print(f"❌ unknown entry '{entry}'. valid: {sorted(ENTRY_POINTS)}", flush=True)
        sys.exit(2)
    register_all(BUS)
    # one run id for this whole chain — every agent's token rows are tagged with it, so the
    # dashboard counts "this run" exactly (no timestamp-gap guessing). Set before emit so all
    # handler threads (spawned by the bus) inherit it via the process-wide global.
    import uuid
    from core.agent_context import set_run_id, set_issue_key
    run_id = uuid.uuid4().hex[:12]
    set_run_id(run_id)
    set_issue_key(key)   # token rows tag this → dashboard groups by project (key prefix) or ticket
    base_threads = threading.active_count()  # baseline before any handler runs
    print(f"🚀 Full chain: {key} | entry = {entry} | run_id = {run_id} | "
          f"Redis store = {BUS.store.name} | base threads = {base_threads}", flush=True)
    BUS.emit(make_event(entry, {"issue_key": key, "run_id": run_id}))

    # Handlers run in daemon threads; a long agent run (72B, minutes) emits NO events while
    # working, so quiesce on THREAD activity, not event count. Exit only when no handler
    # thread has been alive for a sustained window (chain paused at PR merge, or complete).
    quiet = 0
    while True:
        time.sleep(10)
        n = len(BUS.log)
        active = threading.active_count() - base_threads  # handler threads still running
        recent = [e["type"] for e in BUS.log[-3:]]
        print(f"   … {n} events | {active} handler-thread(s) busy | recent: {recent}", flush=True)
        quiet = quiet + 1 if active <= 0 else 0
        if quiet >= 6:  # ~60s with no handler running → paused at PR merge, or done
            print(f"⏸️  chain quiesced at {n} events "
                  f"(paused at PR merge, or complete). Exiting.", flush=True)
            break
