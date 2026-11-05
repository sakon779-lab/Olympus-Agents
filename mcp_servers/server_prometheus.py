import sys
import os
import logging
import contextlib
import threading
import time
import uuid
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# ------------------------------------------------------------------
# 🔇 SILENCE MODE & LOGGING
# ------------------------------------------------------------------
logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)

current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)

from core.config import ENV_FILE  # ที่เดียวที่รู้ว่า .env อยู่ไหน (worktree ต้องอ่านของ checkout หลัก)
load_dotenv(ENV_FILE)

# ✅ Force identity BEFORE importing agent (Prometheus resolves its own model/paths)
from core.config import settings
settings.CURRENT_AGENT_NAME = "Prometheus"

try:
    from agents.prometheus.agent import run_prometheus_task
    sys.stderr.write("✅ [DEBUG] Prometheus Agent imported successfully.\n")
except ImportError as e:
    sys.stderr.write(f"❌ [DEBUG] Error importing Prometheus: {e}\n")
    sys.exit(1)

mcp = FastMCP("Olympus - Prometheus")

# ==============================================================================
# 🧠 MEMORY: In-Memory Job Queue
# ==============================================================================
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600


def _prune_expired_jobs():
    now = time.time()
    with JOBS_LOCK:
        to_delete = [
            jid for jid, job in list(JOBS.items())
            if job.get("status") in ("COMPLETED", "FAILED")
            and now - job.get("_completed_at", now) > JOB_TTL_SECONDS
        ]
        for jid in to_delete:
            JOBS.pop(jid, None)


@contextlib.contextmanager
def redirect_stdout_to_stderr():
    original_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        yield
    finally:
        sys.stdout = original_stdout


def background_worker(job_id: str, issue_key: str, resume: bool = False, follow_up: str = ""):
    task_desc = f"Design the technical Design Contract for Jira Ticket: {issue_key}"
    sys.stderr.write(f"▶️ [Worker] Starting Job {job_id}: {task_desc}\n")

    with JOBS_LOCK:
        cancel_event = JOBS[job_id]["cancel_event"]
        JOBS[job_id]["status"] = "RUNNING"

    try:
        with redirect_stdout_to_stderr():
            result = run_prometheus_task(task_desc, job_id=job_id, resume=resume, follow_up=follow_up)

        if cancel_event.is_set():
            sys.stderr.write(f"🚫 [Worker] Job {job_id} cancelled (result discarded).\n")
            return

        with JOBS_LOCK:
            JOBS[job_id]["status"] = "COMPLETED"
            JOBS[job_id]["result"] = result
            JOBS[job_id]["_completed_at"] = time.time()
        sys.stderr.write(f"✅ [Worker] Job {job_id} Finished.\n")

    except Exception as e:
        if cancel_event.is_set():
            sys.stderr.write(f"🚫 [Worker] Job {job_id} cancelled.\n")
            return
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "FAILED"
            JOBS[job_id]["error"] = str(e)
            JOBS[job_id]["_completed_at"] = time.time()
        sys.stderr.write(f"❌ [Worker] Job {job_id} Failed: {e}\n")


# ==============================================================================
# 🛠️ TOOLS (Exposed to Claude)
# ==============================================================================
@mcp.tool()
def start_design_async(issue_key: str, resume_job_id: str = "", follow_up: str = "") -> str:
    """
    Start the Solution Architect (Prometheus) to produce a machine-checkable Design Contract
    for a Jira ticket — the shared spec that Hephaestus (code) and Athena (tests) both build from.
    Returns a Job ID immediately; the agent runs in the background.

    Args:
        issue_key: The Jira Ticket ID (e.g., SCRUM-29)
        resume_job_id: continue an earlier job. HALTED (LLM outage, token cap, crash) → resumes
            from the turn it stopped at, same history, same branch. FINISHED (ended on its own
            verdict) → refused unless `follow_up` says what changed.
        follow_up: with resume_job_id, continue a FINISHED job: the thread reopens at its last
            turn with the whole history plus this ONE message ("the repo changed: …"), stall
            counters reset, budget = old step + max_steps. Jobs finished before 5 Nov 2026 kept
            no history and cannot be continued.
    """
    job_id = resume_job_id.strip() or (str(uuid.uuid4())[:8])
    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "task": issue_key,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }
    thread = threading.Thread(target=background_worker,
                              args=(job_id, issue_key, bool(resume_job_id.strip()), follow_up))
    thread.daemon = True
    thread.start()
    return (f"✅ Prometheus Task Accepted! Job ID: {job_id}\n\n"
            f"Prometheus is analyzing {issue_key} and drafting the Design Contract.\n"
            f"Use 'check_design_status(\"{job_id}\")' to get the result.")


@mcp.tool()
def check_design_status(job_id: str) -> str:
    """Check the status of a Prometheus design task using its Job ID."""
    _prune_expired_jobs()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return f"❌ Job ID {job_id} not found."
        status = job["status"]
        task = job.get("task", "")
        start_time = job.get("start_time", "")
        result = job.get("result")
        error = job.get("error")

    if status == "RUNNING":
        return f"⏳ Prometheus is designing {task}... (Started at {start_time})"
    elif status == "COMPLETED":
        return f"✅ Job {job_id} COMPLETED!\n\nResult:\n{result}"
    elif status == "FAILED":
        return f"❌ Job {job_id} FAILED.\nError: {error}"
    elif status == "CANCELLED":
        return f"🚫 Job {job_id} was cancelled."
    return f"Job {job_id} status: {status}"


@mcp.tool()
def cancel_design_job(job_id: str) -> str:
    """Request cancellation of a running Prometheus task (best-effort; current LLM step finishes first)."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return f"❌ Job ID {job_id} not found."
        status = job["status"]
        if status in ("COMPLETED", "FAILED", "CANCELLED"):
            return f"⚠️ Job {job_id} is already {status}. Nothing to cancel."
        job["cancel_event"].set()
        job["status"] = "CANCELLED"
        job["_completed_at"] = time.time()
    return f"🚫 Cancellation requested for Job {job_id}."


if __name__ == "__main__":
    try:
        from core.llm_client import warmup_ollama
        threading.Thread(
            target=lambda: warmup_ollama(agent_name="Prometheus"),
            daemon=True
        ).start()
    except Exception as _warmup_err:
        sys.stderr.write(f"⚠️ Warmup thread failed to start: {_warmup_err}\n")

    mcp.run()
