"""Every MCP job runs in a FRESH Python process (2 Nov 2026).

Why: an MCP server is one long-lived process. It imported the agent code once, and Python keeps
modules in sys.modules for the life of the process — so every fix to agents/ or core/ needed the
user to quit Claude Desktop and reopen it before the next MCP job saw it. The PLRS-50 round of
2 Nov ran on code two fixes old for exactly that reason.

Now a server only books the job and spawns `python mcp_servers/job_child.py <spec.json>`. The child
imports the agent from disk at that moment, runs it, and writes its result to a file. So:
  - a change to an agent, a skill, a guardrail or core/ reaches the NEXT job with no restart;
    only a change to a server_*.py file itself still needs one
  - cancel kills the child's whole process tree (pytest, robot, git…), not a polite flag the
    current LLM step may never look at — and a killed job's checkpoint still resumes
  - the child's stdin is DEVNULL: the server's stdin is the MCP protocol pipe, and a tool that
    reads stdin (gh, git prompts) must never touch it
  - everything the child prints lands in logs/mcp_jobs/<agent>_<job_id>.out, next to the agent's
    own job log — a crash that used to vanish into the host's stderr is now a file

What stays in-process on purpose: Apollo's consult_* tools answer immediately and need the
reranker already loaded (a fresh process would add 10 s+ per question). Only its async sync jobs
move to a child.
"""
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS_DIR = os.path.join(ROOT, "logs", "mcp_jobs")


def paths(agent: str, job_id: str) -> Dict[str, str]:
    os.makedirs(JOBS_DIR, exist_ok=True)
    base = os.path.join(JOBS_DIR, f"{agent.lower()}_{job_id}")
    return {"spec": base + ".spec.json", "result": base + ".result.json", "out": base + ".out"}


def spawn(agent: str, job_id: str, target: str, kwargs: Dict[str, Any], task: str = "",
          pythonpath: Optional[str] = None) -> subprocess.Popen:
    """Start the job in a fresh process; returns the Popen (stdout/stderr → the .out file)."""
    p = paths(agent, job_id)
    for k in ("result",):
        try:
            os.remove(p[k])
        except OSError:
            pass
    spec = {"agent": agent, "job_id": job_id, "target": target, "kwargs": kwargs, "task": task,
            "result_path": p["result"], "pythonpath": pythonpath}
    with open(p["spec"], "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
    env = dict(os.environ)
    env.pop("OLYMPUS_MCP_SERVER", None)          # the child's stdout is a file, not the pipe
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    out = open(p["out"], "a", encoding="utf-8")
    out.write(f"\n===== job {job_id} ({agent}) started {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    out.flush()
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    child = os.path.join(os.path.dirname(os.path.abspath(__file__)), "job_child.py")
    proc = subprocess.Popen([sys.executable, child, p["spec"]],
                            cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT, creationflags=flags,
                            start_new_session=(os.name != "nt"))
    proc._olympus_out = out                       # closed by wait_result
    return proc


def wait_result(proc: subprocess.Popen, agent: str, job_id: str) -> Dict[str, Any]:
    """Block until the child exits; {"ok": bool, "result"|"error": str, "exit": int}."""
    code = proc.wait()
    try:
        proc._olympus_out.close()
    except Exception:  # noqa: BLE001
        pass
    p = paths(agent, job_id)
    try:
        with open(p["result"], encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {"ok": False, "error": f"the job process exited ({code}) without a result — "
                                      f"see {p['out']}"}
    data["exit"] = code
    return data


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop the child and everything it started (pytest, robot, git, gh …)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def describe(agent: str, job_id: str) -> str:
    """Where to look — the line every status answer ends with."""
    from glob import glob
    p = paths(agent, job_id)
    logs = sorted(glob(os.path.join(ROOT, "logs", agent.lower(), f"*{job_id[:8]}*.log")))
    where = [f"process output: {p['out']}"] + [f"agent log: {x}" for x in logs[-1:]]
    return "\n".join(where)
