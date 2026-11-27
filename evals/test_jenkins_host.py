# -*- coding: utf-8 -*-
"""The KB sync rounds run as a Jenkins job on a node that IS the host (11 Nov 2026).

A scheduler starts a fresh process every round, so run_kb_sync --scheduled must decide from the
state file what the loop daemon kept in memory (when to probe), and its exit code must BE the
verdict Jenkins colours (0 green · 3 yellow · 1/2 red). The job and node definitions are code;
they must point at this machine's checkout through OLYMPUS_HOME, never at a hard-coded path or a
container's copy (the drift the move exists to end). The watchdog keeps the AGENT alive and only
alarms when rounds stop arriving. No Jenkins, no network.
"""
import io
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import run_kb_sync as kb  # noqa: E402
from tools import daemon_watchdog as wd  # noqa: E402
from tools import jenkins_agent as ja  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


now = datetime(2026, 11, 11, 12, 0, 0)
print("== a scheduled round probes only when a probe is due ==")
check("no probe ever → due", kb.probe_due({}, now))
check("probe 40 min ago → not due",
      not kb.probe_due({"probe_at": (now - timedelta(minutes=40)).isoformat()}, now))
check("probe 1h55 ago → due (H/30 jitter does not push it a round later)",
      kb.probe_due({"probe_at": (now - timedelta(minutes=115)).isoformat()}, now))
check("state written before probe_at existed: the probe's own `at` counts",
      not kb.probe_due({"probe": {"at": (now - timedelta(minutes=30)).isoformat()}}, now))

print("\n== run_round carries the last probe time forward ==")
TMP = tempfile.mkdtemp(prefix="jhost_")
kb.STATE_PATH = os.path.join(TMP, "kb_sync_state.json")         # never the real state file
ok_runner = lambda args: (0, "postgres 0 stale, neo4j 0 stale nothing to retire")  # noqa: E731
_probe = kb.run_probe
kb.run_probe = lambda: {"at": "2026-11-11T10:00:00", "clean": True, "passed": 16, "scored": 16}
try:
    r1 = kb.run_round(runner=ok_runner, with_probe=True, now=now)
    r2 = kb.run_round(runner=ok_runner, with_probe=False, now=now + timedelta(minutes=30))
finally:
    kb.run_probe = _probe
check("a probing round records probe_at", r1["probe_at"] == "2026-11-11T10:00:00", r1.get("probe_at"))
check("a round without a probe keeps it", r2["probe_at"] == "2026-11-11T10:00:00", r2.get("probe_at"))

print("\n== the exit code is the verdict Jenkins colours ==")
check("clean → 0", kb.verdict_code({"ok": True, "drift_clean": True, "probe": {"clean": True}}) == 0)
check("drift unclean → 3 (UNSTABLE)", kb.verdict_code({"ok": True, "drift_clean": False}) == 3)
check("probe unclean → 3", kb.verdict_code({"ok": True, "drift_clean": True, "probe": {"clean": False}}) == 3)
check("a failed step → 1 (red), whatever the drift says",
      kb.verdict_code({"ok": False, "drift_clean": True}) == 1)

print("\n== the definitions run THIS checkout, on the host node, with the verdict wired ==")
node = ET.fromstring(ja.node_xml().encode("utf-8"))
check("node is EXCLUSIVE (regression jobs stay in the container)", node.findtext("mode") == "EXCLUSIVE")
check("node label is the one the jobs ask for", node.findtext("label") == ja.LABEL)
check("node placeholders are filled", "{" not in ja.node_xml(), ja.node_xml()[:200])
jobs = ja.job_files()
check("both host jobs are defined", set(jobs) >= {"Olympus-KB-Sync", "Olympus-Security-Nightly"}, jobs)
for job, path in jobs.items():
    x = ET.parse(path).getroot()
    cmd = x.findtext(".//hudson.tasks.BatchFile/command") or ""
    check(f"{job}: runs on the host label", x.findtext("assignedNode") == ja.LABEL)
    check(f"{job}: never two at once", x.findtext("concurrentBuild") == "false")
    check(f"{job}: cd's into %OLYMPUS_HOME% and refuses without it",
          '"%OLYMPUS_HOME%"' in cmd and "if not defined OLYMPUS_HOME" in cmd, cmd)
    check(f"{job}: no hard-coded checkout path, no job-level env that could drift",
          "D:\\" not in cmd and "EMBEDDING" not in cmd and "MODEL" not in cmd, cmd)
    check(f"{job}: has a timeout", x.find(".//hudson.plugins.build__timeout.BuildTimeoutWrapper") is not None)
kbx = ET.parse(jobs["Olympus-KB-Sync"]).getroot()
check("KB sync: --scheduled, every 30 min, exit 3 = UNSTABLE",
      "--scheduled" in kbx.findtext(".//command") and kbx.findtext(".//spec") == "H/30 * * * *"
      and kbx.findtext(".//unstableReturn") == "3")
sec = ET.parse(jobs["Olympus-Security-Nightly"]).getroot()
check("security nightly: its own job, once a day", "--security-nightly" in sec.findtext(".//command")
      and sec.findtext(".//spec") == "H 2 * * *")
# OLY-48 (27 Nov 2026): the vulnerability KB's kept results as a JUnit page, after every KB-sync round
vx = ET.parse(jobs["Olympus-Vulnerabilities"]).getroot()
check("vulnerabilities: runs tools.vuln_report, exit 3 = UNSTABLE",
      "-m tools.vuln_report" in vx.findtext(".//command") and vx.findtext(".//unstableReturn") == "3")
check("vulnerabilities: publishes the JUnit it writes, archives the report",
      vx.findtext(".//hudson.tasks.junit.JUnitResultArchiver/testResults") == "results/vuln/vulnerabilities.xml"
      and "results\\vuln\\vulnerabilities.xml" in vx.findtext(".//command")
      and vx.findtext(".//hudson.tasks.ArtifactArchiver/artifacts") == "results/vuln/*")
check("vulnerabilities: started by every KB-sync round, whatever its colour",
      kbx.findtext(".//hudson.tasks.BuildTrigger/childProjects") == "Olympus-Vulnerabilities"
      and kbx.findtext(".//hudson.tasks.BuildTrigger/threshold/name") == "FAILURE")

print("\n== a read-back that lost a plugin's XML is a problem, not a success ==")
want = open(jobs["Olympus-KB-Sync"], encoding="utf-8").read()
check("identical read-back → no problem", ja.readback_problems(want, want) == [])
dropped = want.replace("<hudson.plugins.build__timeout.BuildTimeoutWrapper", "<x").replace(
    "</hudson.plugins.build__timeout.BuildTimeoutWrapper>", "</x>")
check("timeout wrapper dropped by Jenkins → named",
      any("BuildTimeoutWrapper" in p for p in ja.readback_problems(want, dropped)))

print("\n== the agent: secret by @file, this checkout in its environment ==")
cmd = ja.agent_cmd("java", "agent.jar", r"C:\x\secret")
check("secret goes as @file, never a value", "@C:\\x\\secret" in cmd and cmd[cmd.index("-secret") + 1].startswith("@"))
check("websocket (no TCP port to advertise), named node, work dir",
      "-webSocket" in cmd and cmd[cmd.index("-name") + 1] == ja.name() and "-workDir" in cmd)
env = ja.agent_env({"PATH": "p"})
check("builds inherit OLYMPUS_HOME = this checkout", env["OLYMPUS_HOME"] == ja.ROOT and env["PATH"] == "p")

print("\n== the watchdog: jenkins mode keeps the agent alive, alarms on late rounds ==")
check("daemon mode watches the loop daemon only", list(wd.watched("daemon")) == ["kb_sync"])
w = wd.watched("jenkins")
check("jenkins mode watches the agent and the rounds", set(w) == {"jenkins_agent", "kb_sync"}
      and w["kb_sync"].get("external") and not w["jenkins_agent"].get("external"))
_d, _inc, _holder, _cs = wd.DAEMONS, wd.INCIDENTS, wd.holder, wd.controller_state
wd.controller_state = lambda: "up"
wd.INCIDENTS = os.path.join(TMP, "incidents.jsonl")
state = os.path.join(TMP, "state.json")
open(state, "w").write("{}")
wd.DAEMONS = {"jenkins_agent": dict(wd.ALL["jenkins_agent"]),
              "kb_sync": dict(wd.ALL["kb_sync"], state=state, external=True)}
started, told = [], []
try:
    wd.holder = lambda n: None                                    # agent down, nobody holds kb_sync
    t = os.path.getmtime(state)
    out = wd.check(now=t + 60, starter=lambda n: started.append(n) or 4242, killer=lambda p: None,
                   notifier=lambda a, b: told.append(a), controller=lambda notifier: (True, []))
    check("agent down → started", started == ["jenkins_agent"], started)
    check("a fresh round and no lock holder → kb_sync is fine (between builds)",
          wd.inspect("kb_sync", t + 60)["state"] == "up")
    late = t + wd.STALL_ROUNDS * 1800 + 60
    started.clear()
    wd.holder = lambda n: 1 if n == "jenkins_agent" else None
    out = wd.check(now=late, starter=lambda n: started.append(n), killer=lambda p: None,
                   notifier=lambda a, b: told.append(a), controller=lambda notifier: (True, []))
    check("rounds stopped → alarm, and NOTHING started (Jenkins owns the rounds)",
          not started and any("no kb_sync round" in m for m in out), (started, out))
    out2 = wd.check(now=late + 900, starter=lambda n: started.append(n), killer=lambda p: None,
                    notifier=lambda a, b: told.append(a), controller=lambda notifier: (True, []))
    check("…said once per outage, not every 15 minutes", out2 == [], out2)
    check("…and the session hook says who runs the rounds", "Olympus-KB-Sync" in wd.brief(), wd.brief())
finally:
    wd.DAEMONS, wd.INCIDENTS, wd.holder, wd.controller_state = _d, _inc, _holder, _cs

print("\n== the agent has its own scheduled task; the watchdog starts THAT, not a child of itself ==")
ps = ja.install_script(r"C:\py\pythonw.exe")
check("task runs `run --log` under pythonw (no console)", "pythonw.exe" in ps and " run --log " in ps, ps[:200])
check("at logon, every 5 min (ignored while running), no time limit, restart on failure",
      "-AtLogOn" in ps and "-Minutes 5" in ps and "IgnoreNew" in ps and "-Seconds 0" in ps
      and "-RestartCount 999" in ps, ps)
check("a refused logon trigger falls back to the repeating one", "catch {" in ps and "at-logon refused" in ps)
import subprocess as _sp  # noqa: E402
calls = []
_te, _run = wd._task_exists, wd.subprocess.run
wd._task_exists = lambda t: t == "Olympus-Jenkins-Agent"
wd.subprocess.run = lambda cmd, **kw: calls.append(cmd) or _sp.CompletedProcess(cmd, 0)
try:
    got = wd.start("jenkins_agent")
finally:
    wd._task_exists, wd.subprocess.run = _te, _run
check("with the task registered, the watchdog asks Task Scheduler to start it",
      got == "task:Olympus-Jenkins-Agent" and any("Start-ScheduledTask" in " ".join(c) for c in calls), (got, calls))
import core.daemon_lock as dl  # noqa: E402
_acq, _hold = dl.acquire, dl.holder
dl.acquire, dl.holder = (lambda n: False), (lambda n: 4242)
try:
    rc = ja.run(os.path.join(TMP, "agent.out"))
finally:
    dl.acquire, dl.holder = _acq, _hold
    sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
check("a second copy finding the node held exits 0 (restart-on-failure must not loop)", rc == 0, rc)
check("…and says so in the task's log", "already running" in open(os.path.join(TMP, "agent.out"), encoding="utf-8").read())

print("\n== Jenkins down is Jenkins down: the agent waits, the watchdog names it and starts Docker (23 Nov 2026) ==")
import urllib.error as _ue  # noqa: E402


class _Opener:
    def __init__(self, exc=None, status=200):
        self.exc, self.status, self.urls = exc, status, []

    def open(self, req, timeout=None):
        self.urls.append(getattr(req, "full_url", req))
        if getattr(self, "order", None) is not None:
            self.order.append("download")
        if self.exc:
            raise self.exc
        o = self

        class _R:
            status = o.status

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _R()


check("nothing listens (ConnectionRefused) → unreachable",
      ja.controller_state(_Opener(_ue.URLError(ConnectionRefusedError(10061, "refused")))) == "unreachable")
check("Jenkins loading (503) → starting",
      ja.controller_state(_Opener(_ue.HTTPError("u", 503, "x", {}, io.BytesIO(b"")))) == "starting")
check("403 → up (a wrong token fails loudly later, it is never waited on)",
      ja.controller_state(_Opener(_ue.HTTPError("u", 403, "x", {}, io.BytesIO(b"")))) == "up")
check("200 → up", ja.controller_state(_Opener()) == "up")

seq, slept, t = ["unreachable", "unreachable", "starting", "up"], [], [0.0]
buf = io.StringIO()
_so = sys.stdout
sys.stdout = buf
try:
    ok = ja.wait_for_controller(probe=lambda: seq.pop(0), sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)),
                                clock=lambda: t[0])
finally:
    sys.stdout = _so
said = buf.getvalue()
check("waits until it answers, asking every WAIT_EVERY_S", ok and slept == [ja.WAIT_EVERY_S] * 3, (ok, slept))
check("…one line when it starts waiting, not one per try, and one when Jenkins is back",
      said.count("waiting") == 1 and "answers again" in said, said)
t[0] = 0.0
sys.stdout = io.StringIO()
try:
    gave_up = ja.wait_for_controller(probe=lambda: "unreachable", sleep=lambda s: t.__setitem__(0, t[0] + s),
                                     clock=lambda: t[0], max_wait_s=90)
finally:
    sys.stdout = _so
check("a max_wait_s is honoured (False)", gave_up is False)

order = []
_acq, _rel, _op, _wfc = dl.acquire, dl.release, ja._opener, ja.wait_for_controller


class _Stop(Exception):
    pass


fake = _Opener(_Stop())
fake.order = order
dl.acquire, dl.release = (lambda n: True), (lambda n: order.append("release"))
ja._opener = lambda: fake
ja.wait_for_controller = lambda opener=None, **kw: order.append("wait")
_jd = ja.settings.JENKINS_AGENT_DIR
ja.settings.JENKINS_AGENT_DIR = os.path.join(TMP, "agentdir")
try:
    try:
        ja.run(os.path.join(TMP, "agent2.out"))
    except _Stop:
        pass
finally:
    dl.acquire, dl.release, ja._opener, ja.wait_for_controller = _acq, _rel, _op, _wfc
    ja.settings.JENKINS_AGENT_DIR = _jd
    sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
check("a start waits for the controller BEFORE the agent.jar download (where 7 starts died on 23 Nov)",
      order[:2] == ["wait", "download"] and fake.urls and "/jnlpJars/agent.jar" in fake.urls[0], (order, fake.urls))
check("…and holds the lock while it waits (released only when run ends)", order[-1] == "release", order)

_d, _inc, _holder = wd.DAEMONS, wd.INCIDENTS, wd.holder
wd.INCIDENTS = os.path.join(TMP, "incidents_ctl.jsonl")
state2 = os.path.join(TMP, "state2.json")
open(state2, "w").write("{}")
wd.DAEMONS = {"jenkins_agent": dict(wd.ALL["jenkins_agent"]),
              "kb_sync": dict(wd.ALL["kb_sync"], state=state2, external=True)}
docker_starts, told = [], []
probe_says, docker_says = ["unreachable"], ["stopped"]


def _ctl(notifier):
    return wd.controller_pass(probe=lambda: probe_says[0], docker=lambda: docker_says[0],
                              docker_starter=lambda: docker_starts.append(1) or 777, notifier=notifier)


try:
    wd.holder = lambda n: None                                   # agent not running either
    late = os.path.getmtime(state2) + wd.STALL_ROUNDS * 1800 + 60  # and rounds are late — same outage
    started = []
    out = wd.check(now=late, starter=lambda n: started.append(n) or 4242, killer=lambda p: None,
                   notifier=lambda a, b: told.append(a), controller=_ctl)
    rows = wd.incidents()
    check("controller down + Docker not running → Docker Desktop started", docker_starts == [1], docker_starts)
    check("…ONE incident, named for the controller, saying Docker was stopped",
          len(rows) == 1 and rows[0]["daemon"] == wd.CONTROLLER and rows[0]["docker"] == "stopped"
          and rows[0]["action"].startswith("started Docker Desktop"), rows)
    check("…no 'jenkins_agent DOWN' and no late-round alarm on top of it",
          not any(r["daemon"] in ("jenkins_agent", "kb_sync") for r in rows) and len(out) == 1, out)
    check("…the agent is still started if it is not even waiting (silently)", started == ["jenkins_agent"], started)
    check("…a notification that names Jenkins", told == ["Olympus: Jenkins is down"], told)
    out = wd.check(now=late + 900, starter=lambda n: started.append(n), killer=lambda p: None,
                   notifier=lambda a, b: told.append(a), controller=_ctl)
    rows = wd.incidents()
    check("15 min later still down: Docker started again, no second incident, no second notification",
          len(docker_starts) == 2 and len(rows) == 1 and rows[0].get("docker_starts") == 1 and out == []
          and len(told) == 1, (docker_starts, rows, out, told))
    docker_says[0] = "starting"
    wd.check(now=late + 1800, starter=lambda n: None, killer=lambda p: None,
             notifier=lambda a, b: told.append(a), controller=_ctl)
    check("Docker Desktop already running (engine coming up) → not started again", len(docker_starts) == 2)
    _cs, _ds = wd.controller_state, wd.docker_state
    wd.controller_state, wd.docker_state = (lambda: "unreachable"), (lambda: "starting")
    try:
        b = wd.brief()
    finally:
        wd.controller_state, wd.docker_state = _cs, _ds
    check("the session hook says Jenkins is down now and what the watchdog did",
          "Jenkins does not answer now" in b and "Jenkins controller was unreachable" in b
          and "not back yet" in b, b)
    probe_says[0] = "up"
    wd.holder = lambda n: 1
    out = wd.check(now=late + 2700, starter=lambda n: None, killer=lambda p: None,
                   notifier=lambda a, b: told.append(a), controller=_ctl)
    rows = wd.incidents()
    check("Jenkins back → the incident gets `recovered` and how long it was down, and a notification",
          rows[0].get("recovered") and rows[0].get("down_s") is not None and any("answers again" in m for m in out)
          and told[-1] == "Olympus: Jenkins is back", (rows, out, told))
    check("…and no late-round alarm right after it: Jenkins' next scheduled round has not come round yet",
          len(rows) == 1 and not any("no kb_sync round" in m for m in out), (rows, out))
    wd.controller_state = lambda: "up"
    try:
        b = wd.brief()
    finally:
        wd.controller_state = _cs
    check("…and the hook says it is back", "back at" in b, b)
    open(wd.INCIDENTS, "w").close()
    probe_says[0], docker_says[0] = "unreachable", "engine"
    docker_starts.clear()
    out = wd.check(now=late, starter=lambda n: None, killer=lambda p: None,
                   notifier=lambda a, b: None, controller=_ctl)
    check("Docker up but Jenkins not → nothing started (a container a person stopped stays stopped), "
          "and the message says to look at the container",
          not docker_starts and out and "docker ps -a" in out[0], (docker_starts, out))
finally:
    wd.DAEMONS, wd.INCIDENTS, wd.holder = _d, _inc, _holder

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
