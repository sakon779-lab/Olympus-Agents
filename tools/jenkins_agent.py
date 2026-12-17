# -*- coding: utf-8 -*-
"""The Jenkins node that IS this machine, and the Olympus jobs that run on it (11 Nov 2026).

    python -m tools.jenkins_agent setup            # create/update the node + every job in jenkins/host/jobs/
    python -m tools.jenkins_agent start            # start the agent detached (what the watchdog does)
    python -m tools.jenkins_agent run              # the agent in the foreground (holds the lock)
    python -m tools.jenkins_agent status           # lock holder + is the node online in Jenkins
    python -m tools.jenkins_agent build <JOB> [--wait]   # queue a build; --wait prints its verdict
    python -m tools.jenkins_agent install          # its own scheduled task (a person runs this once)

Why a node on the host and not another job in the controller's container: the container has its
own checkout, venv and job-level environment, and that copy drifted for seven weeks without a
sound (Olympus-QA-Sync set EMBEDDING_MODEL=nomic-embed-text and wrote 1,332 test vectors the
1024-dim graph could not search). The jobs here run in THIS checkout with THIS .env, the GPU,
Apollo's/Prometheus's clones, the gh login and localhost QA stacks — one environment, the agents'
own. What Jenkins adds is what the loop daemon never had: a build per round with its console log,
red/yellow/green, history, and a "Build now" button.

The definitions are code (jenkins/host/node.xml, jenkins/host/jobs/<Job>.xml); `setup` applies
them and reads them back. The agent's secret is fetched from Jenkins at every start (the
JENKINS_USER / JENKINS_API_TOKEN in .env) and handed to java as @file, never on a command line,
never printed. Builds get OLYMPUS_HOME = this checkout from the agent's environment.

The agent process itself must survive a restart like any daemon: with KB_SYNC_SCHEDULER=jenkins
the watchdog (tools/daemon_watchdog.py, Task Scheduler) keeps it alive instead of the loop daemon.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from core.config import settings  # noqa: E402
from tools.jenkins_job import _auth_header, _crumb, _opener  # noqa: E402

HOST_DIR = os.path.join(ROOT, "jenkins", "host")
LABEL = "olympus-host"


def name() -> str:
    return settings.JENKINS_AGENT_NAME or "windows-host"


def agent_dir() -> str:
    return settings.JENKINS_AGENT_DIR or os.path.join(os.path.expanduser("~"), "jenkins-agent")


def node_xml() -> str:
    with open(os.path.join(HOST_DIR, "node.xml"), encoding="utf-8") as f:
        text = f.read()
    return text.replace("{NAME}", escape(name())).replace("{DIR}", escape(agent_dir()))


def job_files() -> dict:
    d = os.path.join(HOST_DIR, "jobs")
    return {os.path.splitext(f)[0]: os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".xml")}


def _url(path: str) -> str:
    return settings.JENKINS_URL.rstrip("/") + path


def _call(opener, path, data=None, ctype=None, method=None):
    """(status, body). A POST carries the session's crumb; nothing here logs the token."""
    headers = {"Authorization": _auth_header()}
    if data is not None:
        field, crumb = _crumb(opener)
        headers[field] = crumb
        if ctype:
            headers["Content-Type"] = ctype
    req = urllib.request.Request(_url(path), data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _exists(opener, path) -> bool:
    return _call(opener, path)[0] == 200


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def apply_node(opener) -> str:
    n = name()
    if not _exists(opener, f"/computer/{_q(n)}/config.xml"):
        form = {"name": n, "type": "hudson.slaves.DumbSlave", "json": json.dumps({
            "name": n, "nodeDescription": "", "numExecutors": "1", "remoteFS": agent_dir(),
            "labelString": LABEL, "mode": "EXCLUSIVE", "type": "hudson.slaves.DumbSlave",
            "launcher": {"stapler-class": "hudson.slaves.JNLPLauncher", "$class": "hudson.slaves.JNLPLauncher"},
            "retentionStrategy": {"stapler-class": "hudson.slaves.RetentionStrategy$Always",
                                  "$class": "hudson.slaves.RetentionStrategy$Always"},
            "nodeProperties": {"stapler-class-bag": "true"}})}
        st, body = _call(opener, "/computer/doCreateItem", urllib.parse.urlencode(form).encode(),
                         "application/x-www-form-urlencoded")
        if st not in (200, 302):
            raise RuntimeError(f"creating node {n}: HTTP {st} {body[:200]}")
        created = "created"
    else:
        created = "updated"
    st, body = _call(opener, f"/computer/{_q(n)}/config.xml", node_xml().encode("utf-8"), "application/xml")
    if st != 200:
        raise RuntimeError(f"writing node {n} config: HTTP {st} {body[:200]}")
    return f"node {n}: {created} (dir {agent_dir()}, label {LABEL})"


# what must survive the round trip — Jenkins drops XML it cannot bind (an unknown plugin class)
# without an error, so a job is read back and checked, never assumed
_MUST = {"assignedNode": LABEL, "hudson.triggers.TimerTrigger": None,
         "hudson.plugins.build__timeout.BuildTimeoutWrapper": None, "hudson.tasks.BatchFile": None}


def readback_problems(want_xml: str, got_xml: str) -> list:
    want, got = ET.fromstring(want_xml.encode("utf-8")), ET.fromstring(got_xml.encode("utf-8"))
    probs = []
    for tag, val in _MUST.items():
        w, g = want.find(f".//{tag}"), got.find(f".//{tag}")
        if w is None:
            continue
        if g is None:
            probs.append(f"{tag} missing after save")
        elif val is not None and (g.text or "").strip() != val:
            probs.append(f"{tag} = {g.text!r}, want {val!r}")
    for tag in ("spec", "command", "unstableReturn", "timeoutMinutes"):
        w, g = want.find(f".//{tag}"), got.find(f".//{tag}")
        if w is not None and (g is None or (g.text or "").strip() != (w.text or "").strip()):
            probs.append(f"{tag} differs after save")
    return probs


def apply_job(opener, job: str, path: str) -> str:
    with open(path, encoding="utf-8") as f:
        xml = f.read()
    if _exists(opener, f"/job/{_q(job)}/config.xml"):
        st, body = _call(opener, f"/job/{_q(job)}/config.xml", xml.encode("utf-8"), "application/xml")
        verb = "updated"
    else:
        st, body = _call(opener, f"/createItem?name={_q(job)}", xml.encode("utf-8"), "application/xml")
        verb = "created"
    if st != 200:
        raise RuntimeError(f"{job}: HTTP {st} {body[:200]}")
    st, got = _call(opener, f"/job/{_q(job)}/config.xml")
    probs = readback_problems(xml, got) if st == 200 else [f"read back HTTP {st}"]
    return f"job {job}: {verb}" + (" · ⚠️ " + "; ".join(probs) if probs else " · read back ok")


def setup() -> int:
    opener = _opener()
    print(apply_node(opener))
    bad = 0
    for job, path in job_files().items():
        line = apply_job(opener, job, path)
        bad += "⚠️" in line
        print(line)
    return 1 if bad else 0


def _secret(opener) -> str:
    for p in (f"/computer/{_q(name())}/jenkins-agent.jnlp", f"/computer/{_q(name())}/slave-agent.jnlp"):
        st, body = _call(opener, p)
        if st == 200:
            arg = ET.fromstring(body.encode("utf-8")).find(".//application-desc/argument")
            if arg is not None and arg.text:
                return arg.text.strip()
    raise RuntimeError(f"no agent secret for node {name()} (run `python -m tools.jenkins_agent setup` first)")


def _java() -> str:
    home = os.environ.get("JAVA_HOME")
    cand = os.path.join(home, "bin", "java.exe" if os.name == "nt" else "java") if home else None
    java = cand if cand and os.path.exists(cand) else shutil.which("java")
    if not java:
        raise RuntimeError("java not found (JAVA_HOME or PATH) — the agent needs Java 17+")
    return java


def agent_cmd(java: str, jar: str, secret_file: str) -> list:
    """-noReconnect (14 Dec 2026, OLY-50): on 7 Dec the channel died (ping timed out), java logged
    "onReconnect operation completed" and then nothing for five days — alive, holding the lock, the
    node offline. A dead channel now ends the process; Task Scheduler starts a fresh one, and the
    fresh start waits for the controller like any other (wait_for_controller)."""
    return [java, "-Dfile.encoding=UTF-8", "-Dsun.stdout.encoding=UTF-8", "-jar", jar,
            "-url", settings.JENKINS_URL.rstrip("/") + "/", "-name", name(),
            "-secret", "@" + secret_file, "-webSocket", "-noReconnect", "-workDir", agent_dir()]


def agent_env(base: dict = None) -> dict:
    return dict(base if base is not None else os.environ, OLYMPUS_HOME=ROOT,
                PYTHONIOENCODING="utf-8", PYTHONUTF8="1")


TASK_NAME = "Olympus-Jenkins-Agent"
LOG_PATH = os.path.join(ROOT, "logs", "jenkins_agent.out")
WAIT_EVERY_S = 30          # how often a start re-asks a controller that does not answer
WAIT_SAY_EVERY_S = 600     # …and how often it says it is still waiting


def controller_state(opener=None, timeout: int = 10) -> str:
    """'up' | 'starting' (Jenkins answers 503 while it loads) | 'unreachable' (nothing listens: the
    container or Docker itself is down). Any other answer — 401/403 included — is 'up': the controller
    is there, and a wrong token must fail loudly at the next call, never be waited on."""
    req = urllib.request.Request(_url("/login"), method="GET")
    try:
        with (opener or _opener()).open(req, timeout=timeout) as r:
            return "up" if r.status < 500 else "starting"
    except urllib.error.HTTPError as e:
        return "starting" if e.code in (502, 503, 504) else "up"
    except (urllib.error.URLError, OSError):
        return "unreachable"


def wait_for_controller(opener=None, probe=controller_state, sleep=time.sleep, clock=time.time,
                        max_wait_s: float = None) -> bool:
    """Block until the controller answers (23 Nov 2026). The laptop slept; after it woke Docker
    Desktop — and the Jenkins container in it — stayed down for an hour, and every start the
    watchdog made died in a traceback on the agent.jar download (ConnectionRefused), seven times.
    A start now holds its lock and waits, one line when it begins, one every WAIT_SAY_EVERY_S and
    one when Jenkins is back. True = up; False only when max_wait_s passed."""
    t0 = clock()
    said = None
    while True:
        st = probe(opener) if opener is not None else probe()
        if st == "up":
            if said is not None:
                print(f"✅ Jenkins {settings.JENKINS_URL} answers again after {clock() - t0:.0f}s", flush=True)
            return True
        if said is None or clock() - said >= WAIT_SAY_EVERY_S:
            print(f"⏳ Jenkins {settings.JENKINS_URL} is {st} — waiting (asking every {WAIT_EVERY_S}s; "
                  "the watchdog starts Docker Desktop when it is not running)", flush=True)
            said = clock()
        if max_wait_s is not None and clock() - t0 >= max_wait_s:
            return False
        sleep(WAIT_EVERY_S)


def run(log_path: str = None) -> int:
    """The agent in the foreground. `--log` = started by its scheduled task (pythonw, no console):
    everything — this wrapper's lines and java's — goes to that file."""
    from core.daemon_lock import acquire, holder, release
    log = None
    if log_path:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        log = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = log
    if not acquire("jenkins_agent"):
        # another copy holds the node: that is the state we want, not a failure (exit 0 keeps the
        # task's restart-on-failure from looping every minute against a healthy agent)
        print(f"jenkins agent already running (pid {holder('jenkins_agent')})", flush=True)
        return 0
    try:
        d = agent_dir()
        os.makedirs(d, exist_ok=True)
        opener = _opener()
        wait_for_controller(opener)
        jar = os.path.join(d, "agent.jar")
        # the controller's own agent.jar every start: an upgraded Jenkins never meets an old agent
        with opener.open(_url("/jnlpJars/agent.jar"), timeout=60) as r, open(jar + ".part", "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(jar + ".part", jar)
        secret_file = os.path.join(d, "secret")
        with open(secret_file, "w", encoding="utf-8") as f:
            f.write(_secret(opener))
        print(f"🔌 jenkins agent {name()} → {settings.JENKINS_URL} (work dir {d}, OLYMPUS_HOME {ROOT})", flush=True)
        no_window = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW: java is a console app
        rc = subprocess.run(agent_cmd(_java(), jar, secret_file), cwd=d, env=agent_env(),
                            stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT if log else None,
                            creationflags=no_window).returncode
        # the agent is meant to run for ever: java ending is a failure whatever its code, so the
        # task's restart-on-failure starts the next one within a minute (OLY-50)
        print(f"🔌 java ended (exit {rc}) — the task starts a fresh agent", flush=True)
        return rc or 1
    finally:
        release("jenkins_agent")


def install_script(pyw: str) -> str:
    """PowerShell that registers the agent's OWN scheduled task (11 Nov 2026). Started as a child of
    the watchdog it sat in a Windows job object, and restarting the Claude app at 17:15 killed it
    hard (no shutdown line in its log). Under its own task it belongs to Task Scheduler: at logon,
    a 5-minute repeating trigger (ignored while it runs), restart within a minute on failure, no
    time limit. Some machines refuse a logon trigger without admin — then the repeating one alone."""
    script = os.path.join(ROOT, "tools", "jenkins_agent.py")
    action_args = f'"{script}" run --log "{LOG_PATH}"'.replace("'", "''")
    return (f"$a = New-ScheduledTaskAction -Execute '{pyw}' -Argument '{action_args}' -WorkingDirectory '{ROOT}';"
            "$t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) "
            "-RepetitionInterval (New-TimeSpan -Minutes 5);"
            '$t2 = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\\$env:USERNAME";'
            "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries "
            "-AllowStartIfOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) "
            "-RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1);"
            "$d = 'Keeps the Olympus Jenkins agent (node windows-host) connected (tools/jenkins_agent.py)';"
            f"try {{ Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger @($t,$t2) -Settings $s "
            "-Description $d -Force -ErrorAction Stop | Out-Null; 'triggers: at logon + every 5 min' } "
            f"catch {{ Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $s "
            "-Description $d -Force | Out-Null; "
            "'triggers: every 5 min (at-logon refused: ' + $_.Exception.Message + ')' };"
            f"(Get-ScheduledTask -TaskName '{TASK_NAME}').State")


def install() -> int:
    """Register the task, hand the node over to it (the copy the watchdog started is stopped), start it."""
    from tools.daemon_watchdog import _kill_tree, _python
    pyw = _python().replace("python.exe", "pythonw.exe")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", install_script(pyw)],
                       capture_output=True, text=True, timeout=60)
    print((r.stdout + r.stderr).strip())
    if r.returncode != 0:
        return 1
    from core.daemon_lock import holder
    old = holder("jenkins_agent")
    if old:
        print(f"stopping the agent the watchdog started (pid {old}) — the task owns it from now on")
        _kill_tree(old)
        time.sleep(2)
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    f"Start-ScheduledTask -TaskName '{TASK_NAME}'"], capture_output=True, timeout=60)
    for _ in range(12):
        time.sleep(5)
        try:
            if online():
                print(f"✅ node {name()} online, started by the task {TASK_NAME}")
                return 0
        except Exception:  # noqa: BLE001
            pass
    print(f"⚠️ the task is registered but node {name()} is not online yet — see {LOG_PATH}")
    return 1


def online(opener=None) -> bool:
    st, body = _call(opener or _opener(), f"/computer/{_q(name())}/api/json?tree=offline")
    return st == 200 and json.loads(body).get("offline") is False


def node_state(opener=None) -> str:
    """'online' | 'offline' | 'paused' (a person marked the node temporarily offline — never ours to
    undo) | 'unknown' (Jenkins could not say). Never raises."""
    try:
        st, body = _call(opener or _opener(),
                         f"/computer/{_q(name())}/api/json?tree=offline,temporarilyOffline")
        if st != 200:
            return "unknown"
        j = json.loads(body)
    except Exception:                                           # noqa: BLE001
        return "unknown"
    if j.get("temporarilyOffline"):
        return "paused"
    return "offline" if j.get("offline") else "online"


def build(job: str, wait: bool = False, timeout_s: int = 7200) -> int:
    opener = _opener()
    st, body = _call(opener, f"/job/{_q(job)}/api/json?tree=nextBuildNumber")
    if st != 200:
        print(f"❌ {job}: HTTP {st}")
        return 2
    n = json.loads(body)["nextBuildNumber"]
    st, _ = _call(opener, f"/job/{_q(job)}/build", b"")
    if st not in (200, 201, 302):
        print(f"❌ queueing {job}: HTTP {st}")
        return 2
    print(f"⏳ {job} #{n} queued")
    if not wait:
        return 0
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        st, body = _call(opener, f"/job/{_q(job)}/{n}/api/json?tree=result,building,duration,builtOn")
        if st == 200:
            b = json.loads(body)
            if not b.get("building") and b.get("result"):
                _, log = _call(opener, f"/job/{_q(job)}/{n}/consoleText")
                print("\n".join(log.splitlines()[-25:]))
                print(f"{'✅' if b['result'] == 'SUCCESS' else '⚠️'} {job} #{n}: {b['result']} on "
                      f"{b.get('builtOn') or 'built-in'} in {b['duration'] / 1000:.0f}s")
                return 0 if b["result"] == "SUCCESS" else (3 if b["result"] == "UNSTABLE" else 1)
        time.sleep(15)
    print(f"⌛ {job} #{n} still running after {timeout_s}s")
    return 2


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    if cmd == "setup":
        return setup()
    if cmd == "run":
        i = argv.index("--log") if "--log" in argv else -1
        return run(argv[i + 1] if 0 <= i < len(argv) - 1 else None)
    if cmd == "install":
        return install()
    if cmd == "start":
        from tools.daemon_watchdog import start
        print(f"started jenkins agent (pid {start('jenkins_agent')})")
        return 0
    if cmd == "build" and len(argv) > 1:
        return build(argv[1], wait="--wait" in argv)
    if cmd == "status":
        from core.daemon_lock import holder
        pid = holder("jenkins_agent")
        try:
            on = online()
        except Exception as e:                                  # noqa: BLE001
            on = f"unknown ({e})"
        print(f"agent process: {'pid ' + str(pid) if pid else 'not running'} · node {name()} online: {on}")
        return 0 if pid and on is True else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
