# -*- coding: utf-8 -*-
"""A dead daemon is noticed, restarted and catches up (10 Nov 2026).

The KB sync daemon died on 6 Nov 03:47 and was found by hand four days later: the monitor's
"offline" chip was the only sign. Three things now: (1) tools/daemon_watchdog, run by Task
Scheduler, restarts a daemon that is down or stalled, records the incident and notifies; (2) the
next Claude session hears of it (--brief, the SessionStart hook) until someone --acks; (3) the
daemon's windowed steps look back to their last SUCCESS, not a fixed 2 h, so the days it missed
reach the KB. No network; one real detached child process for the start path.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import run_kb_sync as kb  # noqa: E402
from core import daemon_lock  # noqa: E402
from tools import daemon_watchdog as dw  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:400]}")


TMP = tempfile.mkdtemp(prefix="watchdog_eval_")
kb.STATE_PATH = os.path.join(TMP, "kb_sync_state.json")      # never the real state file
NOW = datetime(2026, 11, 10, 18, 0, 0)

print("== the KB sync daemon looks back to each step's last success ==")
check("no previous state (a fresh machine) = the normal window",
      kb.lookback_for("jira", {}, NOW) == kb.LOOKBACK_H)
four_days = {"at": (NOW - timedelta(days=4, hours=14)).isoformat(), "steps": {"jira": {"ok": True}, "code": {"ok": True}}}
check("a state from before last_ok existed: the round's own time counts (4 d 14 h → 111 h)",
      kb.lookback_for("jira", four_days, NOW) == 111, kb.lookback_for("jira", four_days, NOW))
check("…but only for a step that was ok in it",
      kb.lookback_for("jira", dict(four_days, steps={"jira": {"ok": False}}), NOW) == kb.LOOKBACK_H)
check("a round minutes ago = the normal window, never less",
      kb.lookback_for("jira", {"last_ok": {"jira": (NOW - timedelta(minutes=30)).isoformat()}}, NOW) == kb.LOOKBACK_H)
check("the catch-up is capped (KB_SYNC_MAX_CATCHUP_H)",
      kb.lookback_for("jira", {"last_ok": {"jira": "2026-01-01T00:00:00"}}, NOW) == kb.MAX_CATCHUP_H)
check("a broken timestamp falls back to the normal window",
      kb.lookback_for("jira", {"last_ok": {"jira": "yesterday"}}, NOW) == kb.LOOKBACK_H)

calls = []


def runner(fail=()):
    def run(args):
        calls.append(args)
        bad = args[0] in fail
        return (1 if bad else 0), "postgres 0 stale, neo4j 0 stale · nothing to retire"
    return run


with open(kb.STATE_PATH, "w", encoding="utf-8") as f:
    json.dump(four_days, f)
rep = kb.run_round(runner=runner(fail=("tools.sync_registered_code",)), now=NOW)
jira_arg = [a for a in calls if a[0] == "tools.sync_jira_pipeline"][-1][1]
code_arg = [a for a in calls if a[0] == "tools.sync_registered_code"][-1][1]
check("the first round back asks Jira for the whole gap", jira_arg == "111", jira_arg)
check("…and git too", code_arg == "111", code_arg)
check("the state says how far it looked", rep["lookback_h"] == {"jira": 111, "code": 111, "cycle": kb.LOOKBACK_H},
      rep.get("lookback_h"))
cycle_arg = [a for a in calls if a[0] == "tools.sync_status_history"][-1]
check("the status-history step (new, no mark yet) looks back the default window",
      cycle_arg[1:] == ["--since-hours", str(kb.LOOKBACK_H)], cycle_arg)
check("jira succeeded → its mark moves to this round", rep["last_ok"]["jira"] == NOW.isoformat(timespec="seconds"))
check("code FAILED → its mark stays at the old success", rep["last_ok"]["code"] == four_days["at"], rep["last_ok"])
calls.clear()
rep2 = kb.run_round(runner=runner(), now=NOW + timedelta(minutes=30))
code_arg = [a for a in calls if a[0] == "tools.sync_registered_code"][-1][1]
jira_arg = [a for a in calls if a[0] == "tools.sync_jira_pipeline"][-1][1]
check("the next round still catches code up (its failure is not forgotten)", code_arg == "112", code_arg)
check("…while jira is back to the normal window", jira_arg == str(kb.LOOKBACK_H), jira_arg)

print("\n== the watchdog: down → restarted, recorded, notified, told to the next session ==")
dw.LOGS = TMP
dw.INCIDENTS = os.path.join(TMP, "daemon_incidents.jsonl")
# the loop-daemon mode, whatever this machine's .env says (KB_SYNC_SCHEDULER=jenkins here since
# 11 Nov 2026 — the jenkins mode has its own eval, test_jenkins_host)
dw.DAEMONS = {"kb_sync": dict(dw.ALL["kb_sync"])}
dw.DAEMONS["kb_sync"].update(state=kb.STATE_PATH, out=os.path.join(TMP, "kb.out"))
old = time.time() - 4 * 86400
os.utime(kb.STATE_PATH, (old, old))
started, killed, told = [], [], []
fake_start = lambda name: (started.append(name), 4242)[1]  # noqa: E731
fake_kill = killed.append
fake_notify = lambda title, text: told.append(text) or True  # noqa: E731
_holder = dw.holder
dw.holder = lambda name: None
msgs = dw.check(starter=fake_start, killer=fake_kill, notifier=fake_notify)
check("a daemon with no live lock holder is started again", started == ["kb_sync"], started)
check("…a notification says how long it was gone", told and "DOWN" in told[0] and "4.0 days" in told[0], told)
inc = dw.incidents()
check("…and the incident is recorded with the last round and the new pid",
      len(inc) == 1 and inc[0]["what"] == "down" and inc[0]["new_pid"] == 4242 and inc[0]["last_round"], inc)
b = dw.brief()
check("the next Claude session is told (brief names the daemon and the gap)",
      "kb_sync" in b and "4.0 days" in b and "--ack" in b, b)

print("\n== up and fresh = silence; stalled = killed and restarted; a newborn is not stalled ==")
dw.holder = lambda name: 777
os.utime(kb.STATE_PATH, None)
check("--ack clears the incidents", dw.ack() == 1 and dw.incidents() == [])
check("an up, fresh daemon and no incidents: brief says nothing", dw.brief() == "", dw.brief())
started.clear()
check("…and check() does nothing", dw.check(starter=fake_start, killer=fake_kill, notifier=fake_notify) == [] and not started)
stale = time.time() - (dw.STALL_ROUNDS * 1800 + 600)
os.utime(kb.STATE_PATH, (stale, stale))
_born = dw._started_at
dw._started_at = lambda pid: time.time() - 86400
dw.check(starter=fake_start, killer=fake_kill, notifier=fake_notify)
check("alive but silent for STALL_ROUNDS rounds: its tree is killed and it is started again",
      killed == [777] and started == ["kb_sync"], (killed, started))
check("…recorded as stalled", dw.incidents()[-1]["what"] == "stalled")
killed.clear()
started.clear()
dw._started_at = lambda pid: time.time() - 120
check("a process two minutes old has not finished its first round — it is not stalled",
      dw.inspect("kb_sync")["state"] == "up" and not dw.check(starter=fake_start, killer=fake_kill, notifier=fake_notify))
dw._started_at = _born

print("\n== the hook never fails a session start ==")
_inspect = dw.inspect
dw.inspect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lock dir gone"))
r = dw.main(["--brief"])
check("--brief returns 0 even when the check itself raises", r == 0)
dw.inspect = _inspect
dw.holder = _holder

print("\n== start() really detaches, and the started process takes the lock ==")
daemon_lock._LOCK_DIR = TMP
script = os.path.join(TMP, "fake_daemon.py")
with open(script, "w", encoding="utf-8") as f:
    f.write("import sys, time\nsys.path.insert(0, r'" + ROOT + "')\nfrom core import daemon_lock as d\n"
            "d._LOCK_DIR = r'" + TMP + "'\nd.acquire('fake')\ntime.sleep(60)\n")
dw.DAEMONS["fake"] = {"script": script, "state": os.path.join(TMP, "fake.json"),
                      "out": os.path.join(TMP, "fake.out"), "interval_s": 1800}
pid = dw.start("fake")
seen = None
for _ in range(40):
    seen = daemon_lock.holder("fake")
    if seen:
        break
    time.sleep(0.5)
check("the detached daemon runs and holds its lock", bool(seen), (pid, seen))
if seen:
    dw._kill_tree(seen)
subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True) if os.name == "nt" else None
del dw.DAEMONS["fake"]

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
