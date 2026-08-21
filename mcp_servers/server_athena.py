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
# บังคับ Log ออก stderr เพื่อไม่ให้ MCP Protocol (JSON) พัง
logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)
logging.getLogger("langchain").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)

current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)

load_dotenv(os.path.join(project_root, ".env"))

# ✅ IMPORT AGENT (ต้องมีไฟล์ agents/athena/agent.py)
# โหลด agent ตอนถูกเรียก ไม่ใช่ตอนเปิดเซิร์ฟเวอร์ — import ตรงนี้กินเวลาหลายวินาที (เกิน 40
# วินาทีตอนเครื่องเพิ่งบูต) จนชน timeout ~30 วินาทีของ MCP host แล้วโดนตัดทิ้งว่า "โหลดไม่ได้"
# ทั้งที่ process ยังวิ่งอยู่ ตอนเปิดจึงเช็คแค่ว่าโมดูลมีอยู่ (find_spec ไม่รันโค้ดในโมดูล)
import importlib.util

if importlib.util.find_spec("agents.athena.agent") is None:
    sys.stderr.write("❌ [DEBUG] Error importing Athena: module agents.athena.agent not found\n")
    sys.exit(1)


def run_athena_task(*args, **kwargs):
    """เรียก agent ตัวจริง — import ตอนถูกเรียกครั้งแรก"""
    from agents.athena.agent import run_athena_task as _real
    return _real(*args, **kwargs)


sys.stderr.write("✅ [DEBUG] Athena Agent registered (lazy import).\n")

# ตั้งชื่อ Server
mcp = FastMCP("Olympus - Athena")

# ==============================================================================
# 🧠 MEMORY: เก็บสถานะงาน (In-Memory Job Queue)
# ==============================================================================
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600  # prune completed/failed jobs after 1 hour


def _prune_expired_jobs():
    """Remove completed/failed jobs that are older than JOB_TTL_SECONDS."""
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
    """บังคับทุกอย่างที่ Print ให้ไปออก stderr (Console) ไม่กวน MCP"""
    original_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        yield
    finally:
        sys.stdout = original_stdout


# ==============================================================================
# 👷 WORKER: คนทำงานเบื้องหลัง
# ==============================================================================
def background_worker(job_id: str, issue_key: str):
    """รัน Athena ใน Thread แยก"""
    task_desc = f"Design Test Cases for Jira Ticket: {issue_key}"
    sys.stderr.write(f"▶️ [Worker] Starting Job {job_id}: {task_desc}\n")

    with JOBS_LOCK:
        cancel_event = JOBS[job_id]["cancel_event"]
        JOBS[job_id]["status"] = "RUNNING"
        JOBS[job_id]["log"] = "Athena is analyzing requirements..."

    try:
        with redirect_stdout_to_stderr():
            result = run_athena_task(task_desc)

        # ถ้าถูก cancel ระหว่างรัน ไม่ต้อง overwrite status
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
def start_qa_design_async(issue_key: str) -> str:
    """
    Start the QA Agent (Athena) to design test cases for a specific Jira Ticket.
    Returns a Job ID immediately. The agent runs in the background.

    Args:
        issue_key: The Jira Ticket ID (e.g., SCRUM-26)
    """
    job_id = str(uuid.uuid4())[:8]

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "task": issue_key,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    # 🚀 Fire Thread
    thread = threading.Thread(target=background_worker, args=(job_id, issue_key))
    thread.daemon = True
    thread.start()

    return f"✅ Athena Task Accepted! Job ID: {job_id}\n\nAthena is analyzing {issue_key} and designing test cases.\nPlease use 'check_qa_status(\"{job_id}\")' to get the result."


@mcp.tool()
def check_qa_status(job_id: str) -> str:
    """
    Check the status of an Athena QA task using its Job ID.
    """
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
        return f"⏳ Athena is working on {task}... (Started at {start_time})\nCheck the terminal logs for details."
    elif status == "COMPLETED":
        return f"✅ Job {job_id} COMPLETED!\n\nResult:\n{result}"
    elif status == "FAILED":
        return f"❌ Job {job_id} FAILED.\nError: {error}"
    elif status == "CANCELLED":
        return f"🚫 Job {job_id} was cancelled."

    return f"Job {job_id} status: {status}"


@mcp.tool()
def cancel_qa_job(job_id: str) -> str:
    """
    Request cancellation of a running Athena QA task.
    The current LLM step will finish before the job stops (best-effort cancellation).

    Args:
        job_id: The Job ID returned by start_qa_design_async.
    """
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

    return f"🚫 Cancellation requested for Job {job_id}. The current step will finish, then the job will stop."


if __name__ == "__main__":
    # 🔥 Warm-up model เบื้องหลัง — pod ใหม่ cold start เกิน timeout ของ query_qwen
    # import ของ warm-up (core.config → network_fix, llm_client) ย้ายเข้าไปในเธรดด้วย:
    # เดิม main thread ต้องรอ import ~4 วินาทีก่อนถึง mcp.run() ซึ่งนับรวมอยู่ในเวลาที่ host
    # รอ initialize — เธรดคือที่ของงานช้าอยู่แล้ว ตัว warm-up ทำงานเหมือนเดิมทุกอย่าง
    def _warmup():
        try:
            from core.llm_client import warmup_ollama
            warmup_ollama(agent_name="Athena")
        except Exception as _warmup_err:
            sys.stderr.write(f"⚠️ Warmup thread failed to start: {_warmup_err}\n")

    threading.Thread(target=_warmup, daemon=True).start()

    mcp.run()