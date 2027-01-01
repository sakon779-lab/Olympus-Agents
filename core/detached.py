"""Start a program that must outlive whoever started it (OLY-67).

The KB sync round runs as a Jenkins build on the host node. When a build ends, Jenkins kills
every process that carries the build's cookie in its environment — whatever Windows job or
process group it was started in. ONODE-110's vuln fix chain, started detached by the round,
died at 05:00:15.7 on 31 Dec 2026: the same millisecond KB-Sync #1985 finished. So a program
meant to keep running leaves those variables behind.
"""
import os
import subprocess
import sys
from typing import Dict, List, Optional

# What Jenkins's ProcessTreeKiller matches a process by (current and legacy names).
JENKINS_COOKIES = ("JENKINS_NODE_COOKIE", "BUILD_ID", "HUDSON_COOKIE", "JENKINS_SERVER_COOKIE")


def outliving_env(base: Optional[Dict[str, str]] = None, **extra: str) -> Dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in JENKINS_COOKIES}
    env.update(extra)
    return env


def spawn(args: List[str], log_path: str, cwd: str, popen=subprocess.Popen) -> int:
    """`python <args>` detached, output appended to `log_path`; returns the pid."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP \
            | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    with open(log_path, "ab") as out:
        p = popen([sys.executable, *args], cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                  stdin=subprocess.DEVNULL, creationflags=flags,
                  env=outliving_env(PYTHONIOENCODING="utf-8"))
    return getattr(p, "pid", 0)
