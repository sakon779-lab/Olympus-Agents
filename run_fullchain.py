"""Drive the full A2A chain on the host, feeding the containerized /monitor.

The Docker gateway is the dashboard (choreography OFF, reads Redis). This script is the
engine: it registers the choreography and runs the agents here on the host (where Ollama,
git, and docker live), writing every event to the SAME Redis the gateway reads — so
http://localhost:8100/monitor lights up live as the chain drives itself.

    python run_fullchain.py SCRUM-37                    # full chain (from Prometheus)
    python run_fullchain.py SCRUM-37 design.approved   # resume: skip Prometheus+Themis, run Athena+Hephaestus
    python run_fullchain.py SCRUM-37 --why "TC-014 red: the CHECK never reached the DB"
                                                       # a design revision, with its reason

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
    "ui.requested",      # a UI card whose contract is published: Iris draws, then gate 1 goes on
    "design.approved",   # skip Prometheus+Themis: Athena+Hephaestus on the published contract
    "testcsv.ready",     # re-run Themis gate2 against the existing test CSV
    "testcsv.approved",  # skip gate 2: publish the CSV PR and run Hephaestus on the approved design
    "code.rejected",     # a person sends the developer back with --why (2 Jan 2027: DECO-86's
                         # QA defect round was spent and "a person decides" had no way to say so)
    "code.ready",        # re-review an EXISTING branch at gate 3 (no rework)
    "code.candidate",    # a merge-is-release card: test its PR on QA, merge only if QA passes
                         # (OLY-73; a person's go for a candidate held because it changes the database)
    "code.merged",       # skip to Hermes (deploy QA)
    "deploy.done",       # skip to Artemis (run tests)
}

if __name__ == "__main__":
    # --why "<reason>": a revision a PERSON asks for carries its reason into the round, the same
    # way Themis's gaps do. Without it Prometheus got a bare "design ONODE-12", re-read its own
    # published contract and copied the very paragraph the revision was meant to change.
    why = None
    argv = list(sys.argv[1:])
    if "--why" in argv:
        i = argv.index("--why")
        why = argv[i + 1] if i + 1 < len(argv) else None
        del argv[i:i + 2]
        if not why:
            print("❌ --why needs the reason as its argument", flush=True)
            sys.exit(2)
    # --resume-paused (OLY-59): the event and payload a spent provider balance stopped, recorded in
    # core/chain_pause.py; the agent that halted continues its own job from its checkpoint
    resume_paused = "--resume-paused" in argv
    if resume_paused:
        argv.remove("--resume-paused")
    key = argv[0] if len(argv) > 0 else "SCRUM-37"
    entry = argv[1] if len(argv) > 1 else "design.requested"
    paused_payload = None
    if resume_paused:
        from core import chain_pause
        rec = chain_pause.get(key)
        if not rec:
            print(f"❌ no paused chain recorded for {key} (python -m core.chain_pause)", flush=True)
            sys.exit(2)
        entry, paused_payload = rec["event"], dict(rec.get("payload") or {})
        print(f"▶️ resuming {key}'s paused chain at {entry} ({rec.get('agent')} job {rec.get('job_id')})",
              flush=True)
    # ui.requested too (ONODE-53, 9 Nov 2026): a person's design decision goes to Iris as her gap
    # design.approved too (OLY-55, 29 Dec 2026): a person's reason why delivered test rows are wrong
    # reaches the test designer as her revision's gaps (ONODE-106 TC-015/017 on QA main)
    if why and entry not in ("design.requested", "ui.requested", "design.approved", "code.rejected"):
        print("❌ --why only applies to the design.requested, ui.requested, design.approved and "
              "code.rejected entries", flush=True)
        sys.exit(2)
    if entry == "code.rejected" and not why:
        print("❌ code.rejected needs --why: the developer is sent back with the reason as his gap",
              flush=True)
        sys.exit(2)
    if entry not in ENTRY_POINTS:
        print(f"❌ unknown entry '{entry}'. valid: {sorted(ENTRY_POINTS)}", flush=True)
        sys.exit(2)
    # one chain at a time on this machine (core/chain_lock.py, 27 Nov 2026): the daemon can start
    # a chain on its own now (a vulnerability fix card), and two chains share the QA stack
    from core import chain_lock
    if not chain_lock.claim(key) and os.getenv("CHAIN_ALLOW_PARALLEL") != "1":
        print(f"❌ another chain is running on this machine ({chain_lock.holder() or 'pid unknown'}). "
              f"One chain at a time — wait for it, or set CHAIN_ALLOW_PARALLEL=1 on purpose.", flush=True)
        sys.exit(3)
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
    # the bus log is the durable store's (Redis), shared by every run and capped at 500: its
    # length and its last entries are everybody's. Count THIS run's events by id
    # (21 Dec 2026: ONODE-82/83 printed "500 events" and other runs' event types all along).
    before = {e.get("id") for e in BUS.log}
    payload = {"issue_key": key, "run_id": run_id}
    if paused_payload:
        payload = {**paused_payload, "issue_key": key, "run_id": run_id}
    if why:
        payload.update({"gaps": [why], "summary": "a revision requested by a person",
                        "requested_by": "a human reviewer"})
    BUS.emit(make_event(entry, payload))

    # Handlers run in daemon threads; a long agent run (72B, minutes) emits NO events while
    # working, so quiesce on THREAD activity, not event count. Exit only when no handler
    # thread has been alive for a sustained window (chain paused at PR merge, or complete).
    quiet = 0
    while True:
        time.sleep(10)
        mine = [e for e in BUS.log if e.get("id") not in before]
        n = len(mine)
        active = threading.active_count() - base_threads  # handler threads still running
        recent = [e["type"] for e in mine[-3:]]
        print(f"   … {n} events | {active} handler-thread(s) busy | recent: {recent}", flush=True)
        quiet = quiet + 1 if active <= 0 else 0
        if quiet >= 6:  # ~60s with no handler running → paused at PR merge, or done
            print(f"⏸️  chain quiesced at {n} events "
                  f"(paused at PR merge, or complete). Exiting.", flush=True)
            break
