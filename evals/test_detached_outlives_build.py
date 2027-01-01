"""A program the KB sync round starts must outlive the Jenkins build (OLY-67).

ONODE-110's chain died at 05:00:15.7 on 31 Dec 2026, the millisecond KB-Sync #1985 ended:
Jenkins kills every process carrying the build's cookie. Real child processes here.
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import detached  # noqa: E402

fails = []


def check(cond, msg):
    print(("  ✅ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


print("== the cookies are left behind, everything else is kept ==")
env = detached.outliving_env({"JENKINS_NODE_COOKIE": "x", "BUILD_ID": "1985", "HUDSON_COOKIE": "y",
                              "JENKINS_SERVER_COOKIE": "z", "PATH": "p", "BUILD_NUMBER": "1985"}, A="1")
check(not set(detached.JENKINS_COOKIES) & set(env), "no Jenkins cookie in the child's environment")
check(env.get("PATH") == "p" and env.get("BUILD_NUMBER") == "1985" and env.get("A") == "1",
      "other variables kept, extras added")

print("== a real detached child does not carry the build's cookie ==")
with tempfile.TemporaryDirectory() as d:
    script, out, log = os.path.join(d, "c.py"), os.path.join(d, "env.txt"), os.path.join(d, "c.log")
    open(script, "w").write(
        "import os,sys\nopen(sys.argv[1],'w').write(','.join(k for k in os.environ "
        "if k in ('JENKINS_NODE_COOKIE','BUILD_ID','PYTHONIOENCODING')))\n")
    os.environ["JENKINS_NODE_COOKIE"], os.environ["BUILD_ID"] = "cookie-1985", "1985"
    try:
        pid = detached.spawn([script, out], log, cwd=d)
    finally:
        os.environ.pop("JENKINS_NODE_COOKIE"), os.environ.pop("BUILD_ID")
    for _ in range(100):
        if os.path.exists(out) and open(out).read():
            break
        time.sleep(0.1)
    seen = open(out).read() if os.path.exists(out) else "<child never wrote>"
    check(pid > 0, f"child started (pid {pid})")
    check(seen == "PYTHONIOENCODING", f"child sees only PYTHONIOENCODING of the three (saw {seen!r})")

print("== both places the round starts a chain from use it ==")
for rel in ("core/vuln_kb.py", "core/chain_pause.py"):
    src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
    body = src[src.index("def _spawn("):].split("\ndef ", 1)[0]
    check("detached.spawn(" in body and "Popen" not in body, f"{rel} _spawn goes through core.detached")

print("\n" + ("❌ %d failed" % len(fails) if fails else "✅ all checks passed"))
sys.exit(1 if fails else 0)
