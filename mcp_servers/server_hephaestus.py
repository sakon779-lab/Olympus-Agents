import sys
import os

# บอก llm_client (และใครก็ตามที่อยาก reconfigure stdout) ว่านี่คือ MCP server —
# stdout คือท่อ JSON-RPC ห้ามใครแตะ (reconfigure ระหว่าง transport ใช้งาน = ค้างทั้ง server)
os.environ["OLYMPUS_MCP_SERVER"] = "1"
import logging
import contextlib
import threading
import time
import uuid
import io  # เพิ่ม io
# ------------------------------------------------------------------
# 1. 🛑 STOP STDOUT LEAKS IMMEDIATELY (ทำก่อน import อื่นๆ)
# ------------------------------------------------------------------
if sys.platform == "win32":
    # บังคับ UTF-8
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
try:
    import core.network_fix
except ImportError:
    pass
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# ------------------------------------------------------------------
# 🔇 SILENCE MODE & LOGGING
# ------------------------------------------------------------------
logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)
logging.getLogger("langchain").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)

current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)

from core.config import ENV_FILE  # ที่เดียวที่รู้ว่า .env อยู่ไหน (worktree ต้องอ่านของ checkout หลัก)
load_dotenv(ENV_FILE)

# C-extension (DLL) ทั้งหมดในห่วงโซ่ต้องโหลดบน main thread ก่อน event loop เริ่ม —
# การโหลด DLL จากเธรดใดๆ ระหว่าง loop วิ่งค้างทั้ง server (py-spy 2026-08-22:
# create_module ของ numpy ค้างตลอดกาล ทั้งบน loop เองและใน preload thread)
# รวม ~2 วินาที — ถูกกว่า timeout ของ host มาก ส่วน pure-python หนักๆ ไป preload thread
import numpy  # noqa: F401
import psycopg2  # noqa: F401
import sqlalchemy  # noqa: F401
import chromadb  # noqa: F401
try:
    import onnxruntime  # noqa: F401
except ImportError:
    pass

# Import Agent
# โหลด agent ตอนถูกเรียก ไม่ใช่ตอนเปิดเซิร์ฟเวอร์ — import ตรงนี้กินเวลาหลายวินาที (เกิน 40
# วินาทีตอนเครื่องเพิ่งบูต) จนชน timeout ~30 วินาทีของ MCP host แล้วโดนตัดทิ้งว่า "โหลดไม่ได้"
# ทั้งที่ process ยังวิ่งอยู่ ตอนเปิดจึงเช็คแค่ว่าโมดูลมีอยู่ (find_spec ไม่รันโค้ดในโมดูล)
import importlib.util

if importlib.util.find_spec("agents.hephaestus.agent") is None:
    sys.stderr.write("❌ [DEBUG] Error importing Hephaestus: module agents.hephaestus.agent not found\n")
    sys.exit(1)


# Jobs run in a FRESH process (mcp_servers/job_process.py): the agent is imported from disk
# per job, so a change to agents/, skills or core/ reaches the next job with no MCP restart.
# Only a change to THIS file needs one. The server never imports the agent itself any more.
from mcp_servers import job_process  # noqa: E402

JOB_TARGET = "agents.hephaestus.agent:run_hephaestus_task"

sys.stderr.write("✅ [DEBUG] Hephaestus registered (each job runs in a fresh process).\n")

mcp = FastMCP("Olympus - Hephaestus")

# ==============================================================================
# 🧠 MEMORY: เก็บสถานะงาน (In-Memory Job Queue)
# ==============================================================================
# เก็บสถานะงาน: { "job_id": {"status": "running/done/failed", "result": "..."} }
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600


def _prune_expired_jobs():
    now = time.time()
    with JOBS_LOCK:
        to_delete = [
            jid for jid, job in list(JOBS.items())
            if job.get("status") in ("COMPLETED", "FAILED", "CANCELLED")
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


# ==============================================================================
# 👷 WORKER: คนทำงานเบื้องหลัง
# ==============================================================================
def background_worker(job_id: str, task_description: str, resume: bool = False, follow_up: str = ""):
    """ฟังก์ชันที่จะรันใน Thread แยก ไม่บล็อก Claude"""
    sys.stderr.write(f"▶️ [Worker] Starting Job {job_id}: {task_description}\n")

    with JOBS_LOCK:
        cancel_event = JOBS[job_id]["cancel_event"]
        JOBS[job_id]["status"] = "RUNNING"
        JOBS[job_id]["log"] = "Started..."

    try:
        proc = job_process.spawn("Hephaestus", job_id, JOB_TARGET,
                                 {"task": task_description, "job_id": job_id, "resume": resume, "follow_up": follow_up},
                                 task=task_description)
        with JOBS_LOCK:
            JOBS[job_id]["proc"] = proc
        out = job_process.wait_result(proc, "Hephaestus", job_id)
        if not out.get("ok") and not cancel_event.is_set():
            raise RuntimeError(out.get("error") or "job process failed")
        result = out.get("result")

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
# 🛠️ TOOLS
# ==============================================================================

# mcp_servers/server_hephaestus.py

@mcp.tool()
def assign_task_async(task_description: str, resume_job_id: str = "", follow_up: str = "") -> str:
    """
    Start a long-running coding task. Returns a Job ID immediately.

    resume_job_id: continue a job that HALTED (LLM outage, token cap, crash) from the turn it
    stopped at — same history, same branch. A job that ended on its own verdict (stalled,
    determined) refuses a plain resume. Pass the same task_description.
    follow_up: with resume_job_id, continue a FINISHED job: the thread reopens at its last turn
    with the whole history plus this ONE message ("the repo changed: …"), stall counters reset,
    budget = old step + max_steps. Jobs finished before 5 Nov 2026 kept no history and cannot
    be continued.
    """
    job_id = resume_job_id.strip() or str(uuid.uuid4())[:8]
    agent_name = "hephaestus"  # ✅ กำหนดชื่อตรงนี้

    clean_task_description = task_description

#     # ปรับ Prompt ให้สั่ง Agent ส่ง agent_name ด้วย
#     augmented_task_description = f"""{task_description}
#
# --------------------------------------------------
# [SYSTEM CONTEXT]
# Current Job ID: {job_id}
# Agent Name: {agent_name}
#
# 👉 **CRITICAL INSTRUCTION**:
# If you need to initialize the workspace (git clone/checkout), you MUST call:
# `git_setup_workspace(issue_key='...', agent_name='{agent_name}', job_id='{job_id}')`
#
# This ensures the branch name is unique and correctly tagged (e.g., feature/SCRUM-29-{agent_name}-{job_id}).
# --------------------------------------------------
# """

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "task": task_description,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, clean_task_description, bool(resume_job_id.strip()), follow_up)
    )
    thread.daemon = True
    thread.start()

    return f"✅ Task Accepted! Job ID: {job_id}\n\nThe agent works in background. Use 'check_task_status(\"{job_id}\")' to monitor."


@mcp.tool()
def check_task_status(job_id: str) -> str:
    """
    Check the status of a background task using its Job ID.
    """
    _prune_expired_jobs()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return f"❌ Job ID {job_id} not found."
        status = job["status"]
        start_time = job.get("start_time", "")
        result = job.get("result")
        error = job.get("error")

    if status == "RUNNING":
        return f"⏳ Job {job_id} is still running... (Started at {start_time})\nCheck the terminal logs for real-time progress."
    elif status == "COMPLETED":
        return f"✅ Job {job_id} COMPLETED!\n\nResult:\n{result}\n\n" + job_process.describe("Hephaestus", job_id)
    elif status == "FAILED":
        return f"❌ Job {job_id} FAILED.\nError: {error}\n\n" + job_process.describe("Hephaestus", job_id)
    elif status == "CANCELLED":
        return f"🚫 Job {job_id} was cancelled."

    return f"Job {job_id} status: {status}"


@mcp.tool()
def cancel_task(job_id: str) -> str:
    """
    Request cancellation of a running Hephaestus task.
    The current LLM step will finish before the job stops (best-effort cancellation).

    Args:
        job_id: The Job ID returned by assign_task_async.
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
        proc = job.get("proc")
    # the job is its own process: stop it and everything it started (pytest, robot, git …).
    # Its last checkpoint stays, so a cancelled agent job can still be resumed.
    if proc is not None:
        job_process.kill_tree(proc)

    return f"🚫 Job {job_id} cancelled — its process was stopped. A halted round can be resumed with resume_job_id."


if __name__ == "__main__":
    mcp.run()
