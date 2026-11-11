# -*- coding: utf-8 -*-
"""Keep the host daemons alive, and say so loudly when one was not (10 Nov 2026).

The KB sync daemon died on 6 Nov at 03:47 and nobody knew for four days: no Jira/status sync,
no code ingest, no drift check, no security nightly. The only sign was a yellow "offline" chip on
/monitor, which nobody opened. A daemon started from a Claude session or a terminal also dies
with that session. So the daemon gets an owner that belongs to no session: Windows Task Scheduler
runs this file every WATCHDOG_EVERY_MIN minutes.

    python -m tools.daemon_watchdog            # check, restart what is down, record + notify
    python -m tools.daemon_watchdog --status   # what is up, and every incident not yet acknowledged
    python -m tools.daemon_watchdog --brief    # silent when all is well (the SessionStart hook)
    python -m tools.daemon_watchdog --ack      # a person has seen the incidents
    python -m tools.daemon_watchdog --install  # register the scheduled task (user level)

Down = no live process holds the daemon's pid lock (core.daemon_lock).
Stalled = alive, but its state file has not been written for WATCHDOG_STALL_ROUNDS rounds (a hung
git or network call inside a round): its process tree is killed and it is started again.
Every incident goes to logs/daemon_incidents.jsonl and a Windows notification (WATCHDOG_TOAST=0
turns that off); the next Claude session is told through --brief until someone runs --ack.
The KB sync daemon catches up by itself once back (run_kb_sync.lookback_for).
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from core.daemon_lock import holder  # noqa: E402

LOGS = os.path.join(ROOT, "logs")
INCIDENTS = os.path.join(LOGS, "daemon_incidents.jsonl")
TASK_NAME = "Olympus-Daemon-Watchdog"
EVERY_MIN = int(os.getenv("WATCHDOG_EVERY_MIN", "15"))
STALL_ROUNDS = int(os.getenv("WATCHDOG_STALL_ROUNDS", "4"))

def _scheduler() -> str:
    """settings.KB_SYNC_SCHEDULER (.env is read by pydantic only — never os.getenv)."""
    try:
        from core.config import settings
        return (settings.KB_SYNC_SCHEDULER or "daemon").strip().lower()
    except Exception:                                           # noqa: BLE001 — the hook never fails
        return "daemon"


ALL = {
    "kb_sync": {"script": "run_kb_sync.py",
                "state": os.path.join(LOGS, "kb_sync_state.json"),
                "out": os.path.join(LOGS, "kb_sync_daemon.out"),
                "interval_s": int(os.getenv("KB_SYNC_INTERVAL_S", "1800"))},
    # the Jenkins node that is this machine (tools/jenkins_agent.py): no state file of its own —
    # up/down by its lock; whether rounds really arrive is judged on kb_sync's state file
    "jenkins_agent": {"script": "tools/jenkins_agent.py", "args": ["run"], "state": None,
                      "out": os.path.join(LOGS, "jenkins_agent.out"), "interval_s": None,
                      # once `python -m tools.jenkins_agent install` registered it, the agent is
                      # started through ITS task, never as this watchdog's child (11 Nov 2026)
                      "task": "Olympus-Jenkins-Agent"},
}


def watched(scheduler: str = None) -> dict:
    """What this machine must keep alive. daemon: the loop daemon. jenkins: the agent, and the
    KB sync rounds are only WATCHED (`external`) — Jenkins starts them, so a quiet state file is
    an alarm for a person (the job or its node is not running), never a process to start."""
    scheduler = scheduler or _scheduler()
    if scheduler == "jenkins":
        return {"jenkins_agent": ALL["jenkins_agent"], "kb_sync": dict(ALL["kb_sync"], external=True)}
    return {"kb_sync": ALL["kb_sync"]}


DAEMONS = watched()
# the merge watcher is retired (the choreography deploys on code.merged); it is not watched


def _python() -> str:
    """python.exe, never pythonw: the daemon prints, and the task runs this file under pythonw."""
    venv = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
    if os.path.exists(venv):
        return venv
    exe = sys.executable
    return exe.replace("pythonw.exe", "python.exe")


def _iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else None


def _age_s(path, now):
    try:
        return now - os.path.getmtime(path)
    except OSError:
        return None


def _started_at(pid):
    try:
        import psutil
        return psutil.Process(pid).create_time()
    except Exception:
        return None


def inspect(name: str, now: float = None) -> dict:
    """{name, state: up|down|stalled, pid, last_round, quiet_s} for one daemon."""
    d, now = DAEMONS[name], now or time.time()
    pid = holder(name)
    quiet = _age_s(d["state"], now) if d["state"] else None
    try:
        last = _iso(os.path.getmtime(d["state"])) if d["state"] else None
    except OSError:
        last = None
    if d.get("external"):
        # started by a scheduler, between rounds nobody holds the lock: only the rounds' arrival counts
        late = quiet is None or quiet > STALL_ROUNDS * d["interval_s"]
        return {"name": name, "state": "late" if late else "up", "pid": pid, "last_round": last,
                "quiet_s": int(quiet) if quiet is not None else None}
    st = "up" if pid else "down"
    if pid and d.get("interval_s"):
        limit = STALL_ROUNDS * d["interval_s"]
        born = _started_at(pid)
        running_for = (now - born) if born else None
        # a fresh process has not finished its first round yet: judge it from its own start
        vals = [x for x in (quiet, running_for) if x is not None]
        quiet_own = min(vals) if vals else None
        if quiet_own is not None and quiet_own > limit:
            st = "stalled"
    return {"name": name, "state": st, "pid": pid, "last_round": last,
            "quiet_s": int(quiet) if quiet is not None else None}


def _kill_tree(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        import signal
        os.kill(pid, signal.SIGKILL)


def _task_exists(task: str) -> bool:
    if os.name != "nt":
        return False
    return subprocess.run(["schtasks", "/Query", "/TN", task], capture_output=True).returncode == 0


def start(name: str):
    """Start the daemon detached from this process, its console and any job it runs in — or, when
    it has a scheduled task of its own, ask Task Scheduler to start that (returns 'task:<name>')."""
    d = DAEMONS.get(name) or ALL[name]
    if d.get("task") and _task_exists(d["task"]):
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        f"Start-ScheduledTask -TaskName '{d['task']}'"], capture_output=True, timeout=60)
        return f"task:{d['task']}"
    os.makedirs(LOGS, exist_ok=True)
    log = open(d["out"], "a", encoding="utf-8", errors="replace")
    kw = dict(cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
              env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    cmd = [_python(), os.path.join(ROOT, d["script"])] + list(d.get("args") or [])
    if os.name != "nt":
        return subprocess.Popen(cmd, start_new_session=True, **kw).pid
    detached, group, breakaway = 0x00000008, 0x00000200, 0x01000000
    try:
        return subprocess.Popen(cmd, creationflags=detached | group | breakaway, **kw).pid
    except OSError:          # the job this runs in forbids breakaway: detached is the best we get
        return subprocess.Popen(cmd, creationflags=detached | group, **kw).pid


def notify(title: str, text: str) -> bool:
    """A Windows notification, best effort (WATCHDOG_TOAST=0 = off)."""
    if os.getenv("WATCHDOG_TOAST", "1") == "0" or os.name != "nt":
        return False
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace("'", "''")  # noqa: E731
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text>"
        f"<text>{esc(text)}</text></binding></visual></toast>');"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show("
        "[Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception:
        return False


def _record(inc: dict):
    os.makedirs(LOGS, exist_ok=True)
    with open(INCIDENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(inc, ensure_ascii=False) + "\n")


def incidents(unacked_only=True) -> list:
    try:
        with open(INCIDENTS, encoding="utf-8") as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
    except OSError:
        return []
    return [r for r in rows if not (unacked_only and r.get("acked"))]


def ack() -> int:
    rows = incidents(unacked_only=False)
    n = sum(1 for r in rows if not r.get("acked"))
    if n:
        stamp = datetime.now().isoformat(timespec="seconds")
        with open(INCIDENTS, "w", encoding="utf-8") as f:
            for r in rows:
                if not r.get("acked"):
                    r["acked"] = stamp
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return n


def _human(s):
    if s is None:
        return "unknown"
    h = s / 3600
    return f"{h / 24:.1f} days" if h >= 48 else (f"{h:.1f} h" if h >= 1 else f"{s / 60:.0f} min")


def check(now: float = None, starter=start, killer=_kill_tree, notifier=notify) -> list:
    """One watchdog pass: every daemon down or stalled is (re)started and the incident recorded."""
    out = []
    for name in DAEMONS:
        s = inspect(name, now)
        if s["state"] == "up":
            continue
        if s["state"] == "late":
            # a scheduler owns these rounds: say so once per outage, start nothing
            if any(r["daemon"] == name and r["what"] == "late" for r in incidents()):
                continue
            _record({"at": datetime.now().isoformat(timespec="seconds"), "daemon": name, "what": "late",
                     "last_round": s["last_round"], "quiet_s": s["quiet_s"], "action": "alerted",
                     "acked": None})
            msg = (f"no {name} round for {_human(s['quiet_s'])} (last {s['last_round'] or 'never'}) — "
                   "the Jenkins job Olympus-KB-Sync or the host node is not running: "
                   "python -m tools.jenkins_agent status")
            notifier("Olympus: KB sync rounds stopped", msg)
            out.append(msg)
            continue
        if s["state"] == "stalled":
            killer(s["pid"])
        pid = starter(name)
        inc = {"at": datetime.now().isoformat(timespec="seconds"), "daemon": name, "what": s["state"],
               "last_round": s["last_round"], "quiet_s": s["quiet_s"], "action": "restarted",
               "new_pid": pid, "old_pid": s["pid"], "acked": None}
        _record(inc)
        msg = (f"{name} was {'DOWN' if s['state'] == 'down' else 'STALLED'} — last round "
               f"{s['last_round'] or 'never'} ({_human(s['quiet_s'])} ago). Restarted (pid {pid}); "
               f"it catches up on its own.")
        notifier("Olympus: a daemon was down", msg)
        out.append(msg)
    return out


def brief() -> str:
    """For the SessionStart hook: nothing when all is well, else what a person must hear."""
    lines = []
    for name in DAEMONS:
        s = inspect(name)
        if s["state"] == "late":
            lines.append(f"⚠️ No Olympus {name} round for {_human(s['quiet_s'])} (last "
                         f"{s['last_round'] or 'never'}). Jenkins runs them (job Olympus-KB-Sync on the "
                         f"host node): `python -m tools.jenkins_agent status`.")
        elif s["state"] != "up":
            lines.append(f"⚠️ Olympus daemon {name} is {s['state'].upper()} now — last round "
                         f"{s['last_round'] or 'never'} ({_human(s['quiet_s'])} ago). "
                         f"`python -m tools.daemon_watchdog` restarts it.")
    for r in incidents():
        did = ("nothing was started — the Jenkins job Olympus-KB-Sync owns the rounds"
               if r.get("action") == "alerted" else "the watchdog restarted it")
        lines.append(f"⚠️ {r['at']}: {r['daemon']} had been {r['what']} for {_human(r.get('quiet_s'))} "
                     f"(last round {r.get('last_round') or 'never'}); {did}.")
    if lines:
        lines.append("Tell the user. After they have seen it: `python -m tools.daemon_watchdog --ack`.")
    return "\n".join(lines)


def install() -> str:
    """Register the scheduled task (current user, no admin): every EVERY_MIN minutes and at logon, hidden."""
    pyw = _python().replace("python.exe", "pythonw.exe")
    script = os.path.join(ROOT, "tools", "daemon_watchdog.py")
    ps = (f"$a = New-ScheduledTaskAction -Execute '{pyw}' -Argument '\"{script}\"' -WorkingDirectory '{ROOT}';"
          f"$t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) "
          f"-RepetitionInterval (New-TimeSpan -Minutes {EVERY_MIN});"
          "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries "
          "-AllowStartIfOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5);"
          # at logon too: after a restart the daemon is back the moment the user signs in, not up
          # to EVERY_MIN later. Some machines refuse a logon trigger without admin — then the
          # repeating trigger alone (it survives a restart; it fires once the user is signed in).
          "$t2 = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\$env:USERNAME\";"
          "$d = 'Restarts the Olympus KB sync daemon when it is down (tools/daemon_watchdog.py)';"
          f"try {{ Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger @($t,$t2) -Settings $s "
          "-Description $d -Force -ErrorAction Stop | Out-Null; 'triggers: every "
          f"{EVERY_MIN} min + at logon' }} catch {{ Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a "
          f"-Trigger $t -Settings $s -Description $d -Force | Out-Null; 'triggers: every {EVERY_MIN} min "
          "(at-logon refused: ' + $_.Exception.Message + ')' };"
          f"(Get-ScheduledTask -TaskName '{TASK_NAME}').State")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--brief" in argv:
        try:
            text = brief()
        except Exception as e:                                  # noqa: BLE001 — a hook never fails
            text = f"(daemon watchdog could not check: {e})"
        if text:
            print(text)
        return 0
    if "--ack" in argv:
        print(f"{ack()} incident(s) acknowledged")
        return 0
    if "--install" in argv:
        print(install())
        return 0
    if "--status" in argv:
        for name in DAEMONS:
            s = inspect(name)
            print(f"{name}: {s['state']} pid={s['pid']} last round {s['last_round']} "
                  f"({_human(s['quiet_s'])} ago)")
        rows = incidents()
        print(f"{len(rows)} unacknowledged incident(s)")
        for r in rows:
            print(f"  {r['at']} {r['daemon']} {r['what']} {_human(r.get('quiet_s'))} → {r['action']} pid {r.get('new_pid')}")
        return 0
    for line in check():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
