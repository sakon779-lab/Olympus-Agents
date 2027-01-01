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
In jenkins mode the Jenkins controller is asked first (23 Nov 2026): when it does not answer, that is
one incident of its own, Docker Desktop is started if it is not running, and the agent is not
reported "down" for it (the agent waits for the controller by itself). When Docker answers and
Jenkins does not, the incident says which of three it is (OLY-50): the container is not running,
Docker's IPv4 port forwarding is wedged (127.0.0.1 hangs, [::1] answers), or Jenkins inside does
not answer.
Disconnected = jenkins mode, the controller up, the agent process alive past its start-up grace,
and Jenkins reporting the node offline on two passes in a row (OLY-50): the process tree is killed
and its task started. A node a person paused is left alone.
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
# a just-started agent downloads agent.jar and connects: not judged by the node's state before this
AGENT_GRACE_S = int(os.getenv("WATCHDOG_AGENT_GRACE_S", "600"))
STATE = os.path.join(LOGS, "watchdog_state.json")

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


# ---------------------------------------------------------------- the Jenkins controller and Docker
# 23 Nov 2026: the laptop slept (battery on 21 Nov, an app's request on 22 Nov). After it woke,
# Docker Desktop — and the Jenkins container in it — did not run for an hour. This watchdog saw
# only "jenkins_agent DOWN, last round never", restarted the agent seven times, and each start died
# on the agent.jar download. The agent was never the broken part. So in jenkins mode the
# controller is asked FIRST: when it does not answer, that is ONE incident named for what is down,
# Docker Desktop is started when it is not running (the user allowed it, 24 Nov 2026), and no
# agent restart or late-round alarm is recorded on top of it — both are the same outage.
CONTROLLER = "jenkins_controller"
DOCKER_EXE = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker",
                          "Docker Desktop.exe")
DOCKER_PROC = "Docker Desktop.exe"


def controller_state() -> str:
    """'up' | 'starting' | 'unreachable' (tools.jenkins_agent.controller_state); never raises."""
    try:
        from tools.jenkins_agent import controller_state as probe
        return probe()
    except Exception:                                           # noqa: BLE001
        return "unreachable"


def _docker_cli():
    import shutil
    return shutil.which("docker") or os.path.join(os.path.dirname(DOCKER_EXE), "resources", "bin", "docker.exe")


def docker_state() -> str:
    """'engine' (the daemon answers) | 'starting' (Docker Desktop runs, its engine does not answer
    yet) | 'stopped' (no Docker Desktop process) | 'absent' (not installed here)."""
    try:
        r = subprocess.run([_docker_cli(), "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return "engine"
    except Exception:                                           # noqa: BLE001
        pass
    try:
        import psutil
        if any((p.info.get("name") or "").lower() == DOCKER_PROC.lower()
               for p in psutil.process_iter(["name"])):
            return "starting"
    except Exception:                                           # noqa: BLE001
        pass
    return "stopped" if os.path.exists(DOCKER_EXE) else "absent"


def start_docker():
    """Start Docker Desktop detached (its containers come back by their restart policy). pid or None."""
    if not os.path.exists(DOCKER_EXE):
        return None
    flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    try:
        return subprocess.Popen([DOCKER_EXE], cwd=os.path.dirname(DOCKER_EXE), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=flags).pid
    except OSError:
        return None


# 20 Dec 2026 (user): "ให้ watchdog restart Docker เองตอนไม่มี chain รัน". A RUNNING Docker Desktop
# that is broken was a person's job (12 Dec: IPv4 forwarding wedged; 23 Nov: an engine that never came
# up) because a restart stops every container, a chain's QA stack included. Now the watchdog restarts
# it itself, only when nothing is using the machine: no chain holds core.chain_lock and no gate or
# red-team probe is registered (core.environments.machine_users). At most once per
# DOCKER_RESTART_COOLDOWN_S; DOCKER_AUTO_RESTART=0 turns it off.
DOCKER_STUCK_S = int(os.getenv("DOCKER_STUCK_S") or 900)          # engine "starting" this long = hung
DOCKER_RESTART_COOLDOWN_S = int(os.getenv("DOCKER_RESTART_COOLDOWN_S") or 1800)


def machine_busy() -> str:
    """What is using the machine right now ("" = nothing): a chain, a gate, a red-team probe."""
    try:
        from core.chain_lock import held
        if held():
            return "a chain is running (core.chain_lock)"
    except Exception:                                           # noqa: BLE001 — unknown is busy
        return "the chain lock could not be read"
    try:
        from core.environments import machine_users
        users = machine_users()
        if users:
            return "in use by " + ", ".join(str(u.get("who") or u.get("pid")) for u in users[:3])
    except Exception:                                           # noqa: BLE001
        return "the machine's users could not be read"
    return ""


def restart_docker() -> tuple:
    """`docker desktop restart` (Docker Desktop's own CLI; containers come back by their restart
    policy). (ok, what it said)."""
    try:
        r = subprocess.run([_docker_cli(), "desktop", "restart"], capture_output=True, text=True, timeout=600)
        return r.returncode == 0, ((r.stdout or "") + (r.stderr or "")).strip()[-300:]
    except Exception as e:                                      # noqa: BLE001
        return False, str(e)[:300]


def _restart_reason(ds: str, why, st: dict, now: float) -> str:
    """Why a RUNNING Docker Desktop should be restarted, or "" — and remembers when its engine was
    first seen starting (the state file), so a hung start is told from a slow one."""
    if ds != "starting":
        st.pop("docker_starting_since", None)
    if ds == "engine" and why == "ipv4-wedged":
        return "its IPv4 port forwarding is wedged"
    if ds == "starting":
        since = st.setdefault("docker_starting_since", now)
        if now - since >= DOCKER_STUCK_S:
            return f"its engine has not come up in {_human(now - since)}"
    return ""


def docker_restart_pass(ds: str, why, busy=None, restarter=None, now: float = None) -> str:
    """Restart a running-but-broken Docker Desktop when nothing uses the machine. The action taken,
    as one phrase for the incident ("" = no reason to restart)."""
    now = now or time.time()
    busy, restarter = busy or machine_busy, restarter or restart_docker
    st = _load_state()
    reason = _restart_reason(ds, why, st, now)
    action = ""
    if reason:
        last = float(st.get("docker_restarted_at") or 0)
        if (os.getenv("DOCKER_AUTO_RESTART") or "1").strip().lower() in ("0", "false", "off", "no"):
            action = f"Docker Desktop not restarted ({reason}; DOCKER_AUTO_RESTART=0)"
        elif now - last < DOCKER_RESTART_COOLDOWN_S:
            action = f"Docker Desktop not restarted again ({reason}; last restart {_human(now - last)} ago)"
        else:
            who = busy()
            if who:
                action = f"Docker Desktop not restarted ({reason}) — {who}; tried again on the next pass"
            else:
                ok, said = restarter()
                st["docker_restarted_at"] = now
                st.pop("docker_starting_since", None)
                action = (f"restarted Docker Desktop ({reason}; nothing was using the machine)" if ok
                          else f"could not restart Docker Desktop ({reason}): {said}")
    _save_state(st)
    return action


def _open_outage():
    """The unacknowledged controller incident not yet recovered, if any."""
    rows = [r for r in incidents() if r["daemon"] == CONTROLLER and not r.get("recovered")]
    return rows[-1] if rows else None


def _recovered_within(seconds: float) -> bool:
    """A controller outage that ended less than `seconds` ago (acknowledged or not)."""
    now = datetime.now()
    for r in incidents(unacked_only=False):
        if r.get("daemon") == CONTROLLER and r.get("recovered"):
            try:
                if (now - datetime.fromisoformat(r["recovered"])).total_seconds() < seconds:
                    return True
            except ValueError:
                pass
    return False


def _rewrite(update):
    rows = incidents(unacked_only=False)
    with open(INCIDENTS, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(update(r), ensure_ascii=False) + "\n")


def _jenkins_port():
    from urllib.parse import urlparse
    try:
        from core.config import settings
        u = urlparse(settings.JENKINS_URL)
    except Exception:                                           # noqa: BLE001
        u = urlparse("http://localhost:8080")
    return u.port or (443 if u.scheme == "https" else 80)


def _http_answers(host: str, port: int, timeout: float = 5) -> bool:
    """Any HTTP answer at all from host:port (a 403 is an answer); a hang or a refusal is not."""
    import http.client
    try:
        c = http.client.HTTPConnection(host, port, timeout=timeout)
        c.request("HEAD", "/login")
        c.getresponse()
        c.close()
        return True
    except Exception:                                           # noqa: BLE001
        return False


def _container_on(port: int):
    """(name, state) of the container that publishes `port`, or (None, None)."""
    try:
        r = subprocess.run([_docker_cli(), "ps", "-a", "--filter", f"publish={port}",
                            "--format", "{{.Names}}\t{{.State}}"],
                           capture_output=True, text=True, timeout=30)
        line = (r.stdout or "").strip().splitlines()
        if r.returncode == 0 and line:
            name, _, state = line[0].partition("\t")
            return name.strip(), state.strip().lower()
    except Exception:                                           # noqa: BLE001
        pass
    return None, None


def unreachable_cause(port: int = None, container=_container_on, answers=_http_answers) -> tuple:
    """Docker answers, Jenkins does not: which part is broken (14 Dec 2026, OLY-50). On 12 Dec
    Docker Desktop's IPv4 port forwarding stopped answering: 127.0.0.1:8080 hung while the container
    was Up and [::1]:8080 answered, and the only hint was "the container is stopped or failing".
    (cause, what to do). Restarting a running Docker Desktop is docker_restart_pass's, and only when
    nothing uses the machine: it stops every container, a running chain's QA stack included."""
    port = port or _jenkins_port()
    name, state = container(port)
    if not name:
        return "no-container", (f"no container publishes port {port} — Jenkins' container is gone or "
                                "was never started: `docker ps -a`")
    if state != "running":
        return "container-stopped", (f"container {name} is {state} — the watchdog never starts a container "
                                     f"a person stopped: `docker start {name}` if that is wanted")
    v4, v6 = answers("127.0.0.1", port), answers("::1", port)
    if v6 and not v4:
        return "ipv4-wedged", (f"Docker Desktop's IPv4 port forwarding is wedged: container {name} is Up and "
                               f"[::1]:{port} answers, 127.0.0.1:{port} does not. Every container reached "
                               "through 127.0.0.1 hangs (Neo4j, Postgres, the QA stacks too). The watchdog "
                               "restarts Docker Desktop itself once no chain runs (it restarts every "
                               "container); to check by hand: "
                               "`python -c \"from core.chain_lock import held; print(held())\"`")
    if v4:
        return "answers-now", f"container {name} answers on 127.0.0.1:{port} now — it was starting or restarting"
    return "container-not-answering", (f"container {name} is Up but answers on neither 127.0.0.1 nor [::1]:{port} "
                                       f"— Jenkins inside is hung or still loading: `docker logs --tail 50 {name}`")


def _load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def _save_state(st: dict):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f)


def node_state() -> str:
    """'online' | 'offline' | 'paused' | 'unknown' (tools.jenkins_agent.node_state); never raises."""
    try:
        from tools.jenkins_agent import node_state as probe
        return probe()
    except Exception:                                           # noqa: BLE001
        return "unknown"


def node_pass(pid: int, now: float = None, node=None, born=None, starter=None, killer=None,
              notifier=None) -> list:
    """The agent process is alive and the controller answers: is the NODE connected? (14 Dec 2026,
    OLY-50.) On 7 Dec the channel died and java hung after its reconnect for five days, holding the
    lock; every pass here said "up". Offline on two passes in a row (one sighting may be a reconnect
    in flight) = the process tree is killed and its task started, one incident. A node a person
    paused, a node Jenkins cannot be asked about, and an agent inside its start-up grace are left alone."""
    now = now or time.time()
    node, born = node or node_state, born or _started_at
    starter, killer, notifier = starter or start, killer or _kill_tree, notifier or notify
    st = _load_state()
    b = born(pid)
    ns = "young" if (b and now - b < AGENT_GRACE_S) else node()
    if ns != "offline":
        if st.pop("node_offline_since", None) is not None:
            _save_state(st)
        return []
    since = st.get("node_offline_since")
    if not since or st.get("node_offline_pid") != pid:
        st.update(node_offline_since=now, node_offline_pid=pid)
        _save_state(st)
        return []
    killer(pid)
    new = starter("jenkins_agent")
    st.pop("node_offline_since", None)
    st.pop("node_offline_pid", None)
    _save_state(st)
    _record({"at": datetime.now().isoformat(timespec="seconds"), "daemon": "jenkins_agent",
             "what": "disconnected", "offline_since": _iso(since), "quiet_s": int(now - since),
             "last_round": None, "action": "restarted", "new_pid": new, "old_pid": pid, "acked": None})
    msg = (f"jenkins_agent was DISCONNECTED — its process (pid {pid}) was alive but Jenkins has shown the "
           f"node offline since {_iso(since)}. Killed and restarted ({new}); it reconnects by itself.")
    notifier("Olympus: the Jenkins node was offline", msg)
    return [msg]


def controller_pass(probe=controller_state, docker=docker_state, docker_starter=start_docker,
                    notifier=notify, cause=unreachable_cause, busy=None, restarter=None) -> tuple:
    """(controller is up, messages). Down: Docker Desktop started if it is not running, restarted if
    it runs broken and nothing uses the machine (docker_restart_pass), one incident per outage (later
    passes record each Docker start/restart on it). Back: the open incident gets `recovered` and the
    outage's length."""
    st = probe()
    now = datetime.now()
    open_inc = _open_outage()
    if st == "up":
        if not open_inc:
            return True, []
        began = datetime.fromisoformat(open_inc["at"])
        down_s = int((now - began).total_seconds())
        stamp = now.isoformat(timespec="seconds")
        _rewrite(lambda r: dict(r, recovered=stamp, down_s=down_s)
                 if r["daemon"] == CONTROLLER and r["at"] == open_inc["at"] and not r.get("recovered") else r)
        msg = f"Jenkins answers again ({_human(down_s)} after the watchdog first saw it down)."
        notifier("Olympus: Jenkins is back", msg)
        return True, [msg]
    ds = docker()
    action = "waited"
    why, how = cause() if ds == "engine" else (None, None)
    if ds == "stopped":
        pid = docker_starter()
        action = f"started Docker Desktop (pid {pid})" if pid else "could not start Docker Desktop"
    else:
        action = docker_restart_pass(ds, why, busy=busy, restarter=restarter) or action
    if open_inc:
        if action.startswith("started") or action.startswith("could not start"):
            _rewrite(lambda r: dict(r, docker_starts=r.get("docker_starts", 0) + 1)
                     if r["daemon"] == CONTROLLER and r["at"] == open_inc["at"] else r)
        elif action.startswith(("restarted", "could not restart")):
            _rewrite(lambda r: dict(r, docker_restarts=r.get("docker_restarts", []) + [action])
                     if r["daemon"] == CONTROLLER and r["at"] == open_inc["at"] else r)
            msg = f"Jenkins is still down — {action}."
            notifier("Olympus: Docker Desktop restarted", msg)
            return False, [msg]
        return False, []
    hint = {"engine": f"Docker answers but Jenkins does not — {how}",
            "starting": "Docker Desktop is running but its engine is not up yet — it usually is within minutes",
            "stopped": "Docker Desktop was not running",
            "absent": "Docker Desktop is not installed here — the controller lives elsewhere"}[ds]
    _record({"at": now.isoformat(timespec="seconds"), "daemon": CONTROLLER, "what": st, "docker": ds,
             "cause": why, "action": action, "recovered": None, "acked": None})
    msg = (f"Jenkins ({st}) does not answer. {hint}. Action: {action}. The agent waits for it and "
           "connects by itself; nothing else is restarted for this outage.")
    notifier("Olympus: Jenkins is down", msg)
    return False, [msg]


def check(now: float = None, starter=start, killer=_kill_tree, notifier=notify,
          controller=controller_pass, node=None) -> list:
    """One watchdog pass: every daemon down or stalled is (re)started and the incident recorded.
    In jenkins mode the controller goes first: while it is down, that outage is the one incident."""
    out = []
    controller_up = True
    if "jenkins_agent" in DAEMONS:
        controller_up, msgs = controller(notifier=notifier)
        out += msgs
    for name in DAEMONS:
        if not controller_up:
            # the agent waits for the controller (tools.jenkins_agent.wait_for_controller); start it
            # if it is not even waiting, without an incident — the controller's is the outage
            if name == "jenkins_agent" and inspect(name, now)["state"] == "down":
                starter(name)
            continue
        s = inspect(name, now)
        if s["state"] == "up":
            if name == "jenkins_agent" and s["pid"]:
                out += node_pass(s["pid"], now=now, node=node, starter=starter, killer=killer,
                                 notifier=notifier)
            continue
        if s["state"] == "late":
            # a scheduler owns these rounds: say so once per outage, start nothing
            if any(r["daemon"] == name and r["what"] == "late" for r in incidents()):
                continue
            if _recovered_within(2 * (DAEMONS[name].get("interval_s") or 1800)):
                # Jenkins just came back: its next scheduled round has not come round yet, and the
                # rounds it missed are the controller's outage, already recorded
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


def _ask_up(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as r:   # noqa: S310
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _ask_start() -> int:
    from core import detached
    return detached.spawn(["-m", "a2a.ask"], os.path.join(ROOT, "logs", "ask", "server.log"), cwd=ROOT)


def ask_pass(up=None, starter=None) -> list:
    """The ask-Apollo service (a2a/ask.py, OLY-68) answers, or is started. Not a daemon whose absence
    loses work — no incident, one line. `ASK_SERVER=0` leaves it alone."""
    if os.getenv("ASK_SERVER", "1") == "0":
        return []
    port = int(os.getenv("ASK_PORT") or 8091)
    if (up or _ask_up)(port):
        return []
    pid = (starter or _ask_start)()
    return [f"ask service did not answer on 127.0.0.1:{port} — started (pid {pid})"]


def brief() -> str:
    """For the SessionStart hook: nothing when all is well, else what a person must hear."""
    lines = []
    if "jenkins_agent" in DAEMONS:
        st = controller_state()
        if st != "up":
            ds = docker_state()
            why = f" {unreachable_cause()[1]}." if ds == "engine" else ""
            lines.append(f"⚠️ Jenkins does not answer now ({st}; Docker: {ds}).{why} The agent waits "
                         "for it; `python -m tools.daemon_watchdog` starts Docker Desktop when it is not running.")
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
        if r["daemon"] == CONTROLLER:
            back = (f"back at {r['recovered']} after {_human(r.get('down_s'))}" if r.get("recovered")
                    else "not back yet")
            why = f", cause: {r['cause']}" if r.get("cause") else ""
            lines.append(f"⚠️ {r['at']}: the Jenkins controller was {r['what']} (Docker: {r.get('docker')}{why}); "
                         f"{r.get('action')}; {back}.")
            continue
        if r.get("what") == "disconnected":
            lines.append(f"⚠️ {r['at']}: the Jenkins node was offline since {r.get('offline_since')} behind a live "
                         f"agent process (pid {r.get('old_pid')}); the watchdog restarted the agent.")
            continue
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
          "$t2 = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\";"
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
        if "jenkins_agent" in DAEMONS:
            print(f"{CONTROLLER}: {controller_state()} · docker: {docker_state()}")
        for name in DAEMONS:
            s = inspect(name)
            print(f"{name}: {s['state']} pid={s['pid']} last round {s['last_round']} "
                  f"({_human(s['quiet_s'])} ago)")
        rows = incidents()
        print(f"{len(rows)} unacknowledged incident(s)")
        for r in rows:
            print(f"  {r['at']} {r['daemon']} {r['what']} {_human(r.get('quiet_s'))} → {r['action']} pid {r.get('new_pid')}")
        return 0
    for line in check() + ask_pass():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
