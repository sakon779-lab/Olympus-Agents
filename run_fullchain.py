"""Drive the full A2A chain on the host, feeding the containerized /monitor.

The Docker gateway is the dashboard (choreography OFF, reads Redis). This script is the
engine: it registers the choreography and runs the agents here on the host (where Ollama,
git, and docker live), writing every event to the SAME Redis the gateway reads — so
http://localhost:8100/monitor lights up live as the chain drives itself.

    python run_fullchain.py SCRUM-37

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

if __name__ == "__main__":
    key = sys.argv[1] if len(sys.argv) > 1 else "SCRUM-37"
    register_all(BUS)
    base_threads = threading.active_count()  # baseline before any handler runs
    print(f"🚀 Full chain trigger: {key} | Redis store = {BUS.store.name} "
          f"| base threads = {base_threads}", flush=True)
    BUS.emit(make_event("design.requested", {"issue_key": key}))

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
