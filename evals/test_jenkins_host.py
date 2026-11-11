# -*- coding: utf-8 -*-
"""The KB sync rounds run as a Jenkins job on a node that IS the host (11 Nov 2026).

A scheduler starts a fresh process every round, so run_kb_sync --scheduled must decide from the
state file what the loop daemon kept in memory (when to probe), and its exit code must BE the
verdict Jenkins colours (0 green · 3 yellow · 1/2 red). The job and node definitions are code;
they must point at this machine's checkout through OLYMPUS_HOME, never at a hard-coded path or a
container's copy (the drift the move exists to end). The watchdog keeps the AGENT alive and only
alarms when rounds stop arriving. No Jenkins, no network.
"""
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
_d, _inc, _holder = wd.DAEMONS, wd.INCIDENTS, wd.holder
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
                   notifier=lambda a, b: told.append(a))
    check("agent down → started", started == ["jenkins_agent"], started)
    check("a fresh round and no lock holder → kb_sync is fine (between builds)",
          wd.inspect("kb_sync", t + 60)["state"] == "up")
    late = t + wd.STALL_ROUNDS * 1800 + 60
    started.clear()
    wd.holder = lambda n: 1 if n == "jenkins_agent" else None
    out = wd.check(now=late, starter=lambda n: started.append(n), killer=lambda p: None,
                   notifier=lambda a, b: told.append(a))
    check("rounds stopped → alarm, and NOTHING started (Jenkins owns the rounds)",
          not started and any("no kb_sync round" in m for m in out), (started, out))
    out2 = wd.check(now=late + 900, starter=lambda n: started.append(n), killer=lambda p: None,
                    notifier=lambda a, b: told.append(a))
    check("…said once per outage, not every 15 minutes", out2 == [], out2)
    check("…and the session hook says who runs the rounds", "Olympus-KB-Sync" in wd.brief(), wd.brief())
finally:
    wd.DAEMONS, wd.INCIDENTS, wd.holder = _d, _inc, _holder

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

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
