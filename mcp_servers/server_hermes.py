import sys
import os
import logging
import contextlib
import threading
import time
import uuid
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("httpx").setLevel(logging.ERROR)

current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)
from core.config import ENV_FILE  # ที่เดียวที่รู้ว่า .env อยู่ไหน (worktree ต้องอ่านของ checkout หลัก)
load_dotenv(ENV_FILE)

from core.config import settings
settings.CURRENT_AGENT_NAME = "Hermes"

try:
    from agents.hermes.agent import run_hermes_deploy
    sys.stderr.write("✅ [DEBUG] Hermes Agent imported successfully.\n")
except ImportError as e:
    sys.stderr.write(f"❌ [DEBUG] Error importing Hermes: {e}\n")
    sys.exit(1)

mcp = FastMCP("Olympus - Hermes")

JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600


def _prune_expired_jobs():
    now = time.time()
    with JOBS_LOCK:
        for jid in [j for j, job in list(JOBS.items())
                    if job.get("status") in ("COMPLETED", "FAILED")
                    and now - job.get("_completed_at", now) > JOB_TTL_SECONDS]:
            JOBS.pop(jid, None)


@contextlib.contextmanager
def redirect_stdout_to_stderr():
    original_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        yield
    finally:
        sys.stdout = original_stdout


def background_worker(job_id: str, issue_key: str):
    sys.stderr.write(f"▶️ [Worker] Deploying {issue_key} (job {job_id})\n")
    with JOBS_LOCK:
        cancel_event = JOBS[job_id]["cancel_event"]
        JOBS[job_id]["status"] = "RUNNING"
    try:
        with redirect_stdout_to_stderr():
            result = run_hermes_deploy(issue_key, job_id=job_id)
        if cancel_event.is_set():
            return
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "COMPLETED" if result.startswith("✅") else "FAILED"
            JOBS[job_id]["result"] = result
            JOBS[job_id]["_completed_at"] = time.time()
    except Exception as e:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "FAILED"
            JOBS[job_id]["error"] = str(e)
            JOBS[job_id]["_completed_at"] = time.time()
        sys.stderr.write(f"❌ [Worker] Job {job_id} Failed: {e}\n")


@mcp.tool()
def start_deploy_async(issue_key: str) -> str:
    """
    Deploy the merged main to the isolated QA environment (Hermes) and signal Artemis.
    Returns a Job ID immediately; the deploy runs in the background.

    Args:
        issue_key: the Jira ticket being deployed (e.g., SCRUM-29)
    """
    job_id = str(uuid.uuid4())[:8]
    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {"task": issue_key, "status": "PENDING",
                        "start_time": time.strftime("%H:%M:%S"), "cancel_event": cancel_event}
    t = threading.Thread(target=background_worker, args=(job_id, issue_key))
    t.daemon = True
    t.start()
    return (f"✅ Hermes deploy accepted! Job ID: {job_id}\n"
            f"Deploying {issue_key} to QA env (:8001). Use 'check_deploy_status(\"{job_id}\")'.")


@mcp.tool()
def check_deploy_status(job_id: str) -> str:
    """Check the status of a Hermes deploy using its Job ID."""
    _prune_expired_jobs()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return f"❌ Job ID {job_id} not found."
        status, task = job["status"], job.get("task", "")
        result, error = job.get("result"), job.get("error")
    if status == "RUNNING":
        return f"⏳ Hermes is deploying {task}..."
    if status == "COMPLETED":
        return f"✅ Job {job_id} COMPLETED!\n\n{result}"
    if status == "FAILED":
        return f"❌ Job {job_id} FAILED.\n{result or error}"
    return f"Job {job_id} status: {status}"


@mcp.tool()
def cancel_deploy_job(job_id: str) -> str:
    """Request cancellation of a running Hermes deploy (best-effort)."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return f"❌ Job ID {job_id} not found."
        if job["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return f"⚠️ Job {job_id} is already {job['status']}."
        job["cancel_event"].set()
        job["status"] = "CANCELLED"
        job["_completed_at"] = time.time()
    return f"🚫 Cancellation requested for Job {job_id}."


if __name__ == "__main__":
    mcp.run()
