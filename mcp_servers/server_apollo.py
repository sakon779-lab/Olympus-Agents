import sys
import os

# บอก llm_client (และใครก็ตามที่อยาก reconfigure stdout) ว่านี่คือ MCP server —
# stdout คือท่อ JSON-RPC ห้ามใครแตะ (reconfigure ระหว่าง transport ใช้งาน = ค้างทั้ง server)
os.environ["OLYMPUS_MCP_SERVER"] = "1"
# this process OWNS the warm reranker on the GPU (core/reranker._pick_device); every other
# process reranks on CPU so the card stays with the embeddings + Apollo (5 Nov 2026)
os.environ.setdefault("OLYMPUS_RERANKER_OWNER", "1")
import logging
import contextlib
import threading
import time
import uuid
import builtins
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# ==============================================================================
# 🛡️ STDOUT PROTECTION & ENCODING FIX
# ==============================================================================
# 1. บังคับ UTF-8 ที่ stderr (แก้ปัญหา Emoji Crash บน Windows)
try:
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

# 2. HIJACK PRINT: บังคับทุกคำสั่ง print() ให้ลง stderr
# สิ่งนี้จะช่วยกันไม่ให้ [DEBUG] logs หลุดไป stdout จนทำให้ JSON พัง
original_print = builtins.print
def patched_print(*args, **kwargs):
    kwargs['file'] = sys.stderr
    original_print(*args, **kwargs)
builtins.print = patched_print

# ------------------------------------------------------------------
# 🔇 LOGGING SETUP
# ------------------------------------------------------------------
logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)
logging.getLogger("langchain").setLevel(logging.ERROR)

# 1. Setup Path
current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)

# 2. Load Environment Variables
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
# SCRUM-53: torch ของ reranker เป็น DLL-bearer ตัวใหญ่สุด — ต้องขึ้นบน main thread ก่อน loop
try:
    import torch  # noqa: F401
    # ไม่บังคับสร้าง CUDA context ตรงนี้ — ถ้า reranker ตัดสินใจลง CPU (VRAM ไม่พอ)
    # context เปล่าๆ จะกิน VRAM ฟรีต่อ server หนึ่งตัว ซึ่งคือสิ่งที่ทำ VLM local ตาย
    # (23 ส.ค.) · warmup() ข้างล่างโหลดโมเดลบน main thread อยู่แล้ว DLL จึงขึ้นครบเหมือนกัน
    # warmup เต็ม (โหลดโมเดล + predict หลอก) ต้องอยู่ตรงนี้ — ห่วงโซ่โมเดลดึง DLL เพิ่ม
    # (tokenizers/safetensors ตอนโหลด, cublas/cudnn ตอน predict แรก) ซึ่งโหลดในเธรดใต้
    # loop ไม่ได้ — เคยเอาไปไว้ใน _preload thread แล้วค้างที่ create_module ทั้ง server
    # (23 ส.ค. ทุก tool timeout เพราะ _IMPORT_LOCK ถูกถือค้าง)
    import sys as _sys
    _sys.path.append(project_root)
    from core import reranker as _reranker_boot
    _reranker_boot.warmup()
except ImportError:
    pass
except Exception as _rr_err:
    print(f"⚠️ Reranker warmup failed (search falls back to vector order): {_rr_err}")

# 3. Import Functions — โหลดตอนถูกเรียก ไม่ใช่ตอนเปิดเซิร์ฟเวอร์
# เดิม import ทั้งก้อนตรงนี้ (agent + pipelines + neo4j_ops) กิน ~8 วินาทีตอน cache อุ่น และเกิน
# 40 วินาทีตอนเครื่องเพิ่งบูต ซึ่งชน timeout ~30 วินาทีของ MCP host — host จึงตัดทิ้งว่า "โหลดไม่ได้"
# ทั้งที่ process ยังวิ่งอยู่ (เหลือเป็นลูกกำพร้ากินแรม) FastMCP ต้องการแค่ signature ตอนลงทะเบียน
# tool ตัวโมดูลจริงจึงเลื่อนไปโหลดตอน tool ตัวแรกถูกเรียก
import importlib
import importlib.util


# import หนักทุกทางต้องจับ lock เดียวกัน: เธรด warm-up กับเธรด tool-call แรก import ห่วงโซ่
# เดียวกัน (llm_client → langchain → transformers) พร้อมกันแล้ว deadlock ด้วย per-module
# import lock ของ Python — จับ lock เฉพาะช่วง import ตัวฟังก์ชันจริงรันนอก lock เสมอ
_IMPORT_LOCK = threading.Lock()


_PRELOAD_MODULES = ("agents.apollo.agent", "tools.sync_jira_pipeline",
                    "tools.sync_code_pipeline", "core.tools.neo4j_ops")
_PRELOAD_DONE = threading.Event()


def _preload():
    """import ห่วงโซ่หนักในเธรดนี้ ก่อนที่ tool call แรกจะมาถึง — FastMCP รัน sync tool
    บนเธรด event loop ตรงๆ และการโหลด DLL (numpy ฯลฯ) บน loop ที่กำลังวิ่ง = ค้างทั้ง server
    (พิสูจน์ 2026-08-22 ด้วย py-spy: MainThread ค้างใน create_module ของ numpy)
    เธรดธรรมดา import ห่วงโซ่เดียวกันใต้ loop ที่วิ่งอยู่ = ปกติ"""
    try:
        time.sleep(2)  # ให้ handshake โหลดเครื่องจักรของ mcp เสร็จก่อน กัน import lock ไขว้กัน
        with _IMPORT_LOCK:
            for _m in _PRELOAD_MODULES:
                importlib.import_module(_m)
        # ห้ามโหลด reranker ที่นี่ — ห่วงโซ่โมเดลมี DLL ของตัวเอง (tokenizers/safetensors/cudnn)
        # โหลดในเธรดใต้ loop ค้างทั้ง server (เจอจริง 23 ส.ค.) — warmup ทำที่ module level แล้ว
    except Exception as _preload_err:
        print(f"⚠️ Preload failed (tools will import on demand): {_preload_err}")
    finally:
        _PRELOAD_DONE.set()


def _lazy(module_path: str, name: str):
    """proxy ที่รอ preload เสร็จแล้วหยิบฟังก์ชันจริง — call site ไม่ต้องแก้
    ถ้า preload พังจะ import เองตรงนี้ (ช้า/เสี่ยงบน loop แต่ไม่เงียบหาย)"""
    def _proxy(*args, **kwargs):
        _PRELOAD_DONE.wait(timeout=180)
        with _IMPORT_LOCK:
            fn = getattr(importlib.import_module(module_path), name)
        return fn(*args, **kwargs)
    _proxy.__name__ = name
    return _proxy


# เช็คแค่ว่าโมดูลมีอยู่จริง (find_spec ไม่รันโค้ดในโมดูล จึงเร็ว) — ของเดิมจับ ImportError ตอนเปิด
for _mod in ("agents.apollo.agent", "tools.sync_jira_pipeline",
             "tools.sync_code_pipeline", "core.tools.neo4j_ops"):
    if importlib.util.find_spec(_mod) is None:
        print(f"❌ [DEBUG] Error importing Apollo components: module {_mod} not found")

ask_guru = _lazy("agents.apollo.agent", "ask_guru")
ask_database_analyst = _lazy("agents.apollo.agent", "ask_database_analyst")
ask_tech_lead = _lazy("agents.apollo.agent", "ask_tech_lead")
sync_codebase_to_graph = _lazy("agents.apollo.agent", "sync_codebase_to_graph")

sync_ticket_to_knowledge_base = _lazy("tools.sync_jira_pipeline", "sync_ticket_to_knowledge_base")
sync_recent_tickets = _lazy("tools.sync_jira_pipeline", "sync_recent_tickets")
sync_recent_jira_to_graph = _lazy("tools.sync_jira_pipeline", "sync_recent_jira_to_graph")

search_test_cases_by_vector = _lazy("core.tools.neo4j_ops", "search_test_cases_by_vector")
get_ticket_automation_coverage = _lazy("core.tools.neo4j_ops", "get_ticket_automation_coverage")
trace_code_impact = _lazy("core.tools.neo4j_ops", "trace_code_impact")
get_test_results = _lazy("core.tools.neo4j_ops", "get_test_results")

run_code_file_sync = _lazy("tools.sync_code_pipeline", "run_code_file_sync")
run_recent_code_sync = _lazy("tools.sync_code_pipeline", "run_recent_code_sync")

from mcp_servers import job_process  # noqa: E402  (sync jobs run in a fresh process)

# 4. Create Server
mcp = FastMCP("Olympus - Apollo")

# ==============================================================================
# 🧠 MEMORY: เก็บสถานะงาน (In-Memory Job Queue)
# ==============================================================================
# Format: { "job_id": {"type": "sync", "status": "running", "result": "..."} }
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
    """Redirect print() to stderr to prevent breaking MCP JSON-RPC protocol"""
    original_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        yield
    finally:
        sys.stdout = original_stdout

# ==============================================================================
# 👷 WORKER: คนทำงานเบื้องหลัง
# ==============================================================================

# 👷 อัปเกรด Worker ให้รองรับงานหลายประเภท
def background_worker(job_id: str, action_type: str, args: dict):
    """Worker อเนกประสงค์สำหรับงาน Async"""
    sys.stderr.write(f"▶️ [Worker] Starting {action_type} Job {job_id}\n")

    # CURRENT_AGENT_NAME เป็น threading.local — worker thread เกิดใหม่จะไม่มีค่า → query_qwen
    # เห็นเป็น agent=Common แล้ว fallback ไป MODEL_NAME (72b) แทน APOLLO_MODEL (coder:32b)
    from core.config import settings as _settings
    _settings.CURRENT_AGENT_NAME = "Apollo"

    with JOBS_LOCK:
        cancel_event = JOBS[job_id]["cancel_event"]
        JOBS[job_id]["status"] = "RUNNING"

    _log_fh = None   # the child writes logs/apollo/<job>.log itself (job_child.py)

    # the sync runs in a FRESH process (mcp_servers/job_process.py) — the pipelines are read from
    # disk per job; only the consult_* tools above stay in this process (they need the reranker
    # warm and must answer immediately)
    targets = {
        "sync_ticket": ("tools.sync_jira_pipeline:sync_ticket_to_knowledge_base",
                        {"issue_key": args.get("issue_key")}),
        "sync_recent": ("tools.sync_jira_pipeline:sync_recent_tickets", {"hours": args.get("hours", 24)}),
        "sync_codebase": ("agents.apollo.agent:sync_codebase_to_graph",
                          {"epic_key": args.get("epic_key", ""),
                           "target_directory": args.get("target_directory")}),
        "sync_code_file": ("tools.sync_code_pipeline:run_code_file_sync",
                           {"file_path": args.get("file_path"), "epic_key": args.get("epic_key", "")}),
        "sync_recent_code": ("tools.sync_code_pipeline:run_recent_code_sync",
                             {"repo_path": args.get("repo_path"), "hours": args.get("hours", 24),
                              "epic_key": args.get("epic_key", "")}),
    }
    try:
        if action_type not in targets:
            result = "Unknown Action"
        else:
            target, kwargs = targets[action_type]
            proc = job_process.spawn("Apollo", job_id, target, kwargs,
                                     task=f"{action_type} {args.get('issue_key') or ''}".strip())
            with JOBS_LOCK:
                JOBS[job_id]["proc"] = proc
            out = job_process.wait_result(proc, "Apollo", job_id)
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
        sys.stderr.write(f"✅ [Worker] Job {job_id} ({action_type}) Finished.\n")

    except Exception as e:
        if cancel_event.is_set():
            sys.stderr.write(f"🚫 [Worker] Job {job_id} cancelled.\n")
            return
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "FAILED"
            JOBS[job_id]["error"] = str(e)
            JOBS[job_id]["_completed_at"] = time.time()
        sys.stderr.write(f"❌ [Worker] Job {job_id} Failed: {e}\n")
    finally:
        if _log_fh is not None:
            logging.getLogger().removeHandler(_log_fh)
            _log_fh.close()

# ==============================================================================
# 🛠️ TOOLS
# ==============================================================================

@mcp.tool()
def sync_codebase_async(epic_key: str = "", target_directory: str = "") -> str:
    """
    Syncs the source code to the Knowledge Graph (Neo4j & Vector DB) (ASYNC).

    Correct sync order: epic → tickets → code. Sync the epic and its child tickets FIRST —
    the mapper links IMPLEMENTS to tickets already in the graph. Code synced too early is
    backfilled when its ticket arrives later, but you get a warning instead of links.
    Supported file types: .py .js .jsx .mjs .ts .tsx .md .sql .c .cc .cpp .h .hpp .ino .ini .gd
    (tools/sync_code_pipeline.SUPPORTED_EXTENSIONS) — other extensions are reported as unsupported.
    Args:
        epic_key: The Jira Epic ticket ID to bind this codebase to (e.g., PLRS-1) — required, no default.
        target_directory: (Optional) Absolute path to the repository. If not provided, uses default workspace.
    """
    job_id = f"code-{str(uuid.uuid4())[:6]}"

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "type": "sync_codebase",
            "target": epic_key,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, "sync_codebase", {
            "epic_key": epic_key,
            "target_directory": target_directory if target_directory else None
        })
    )
    thread.daemon = True
    thread.start()

    return (
        f"🚀 Codebase Sync Started! Job ID: {job_id}\n"
        f"Target Epic: {epic_key}\n\n"
        f"I am scanning the code in the background. "
        f"Please use `check_job_status('{job_id}')` to monitor the progress."
    )

@mcp.tool()
def consult_knowledge_base(question: str, project_key: str = None) -> str:
    """
    Ask Apollo's Knowledge Guru.
    USE THIS TOOL FOR: Deep contextual search, business logic, system impacts,
    and finding relationships between Jira tickets or technical components.
    Also covers project documentation — README/PRODUCT-style .md sections and
    file-header knowledge — so "what is this project / why does this file exist"
    is answered here (SCRUM-50), not only from tickets.
    Powered by a Hybrid GraphRAG (Neo4j) and Vector Search.

    project_key (optional, SCRUM-49): keep results inside one project — accepts
    either a project key ("DECO") or any ticket/epic key from it ("DECO-1").
    Without it the search spans every project in the graph, so tickets from
    unrelated projects can outrank the ones you meant.
    """
    try:
        return ask_guru(question, project_key=project_key)
    except Exception as e:
        return f"❌ Guru Error: {str(e)}"

@mcp.tool()
def consult_database_stats(question: str) -> str:
    """
    Ask Apollo's Data Analyst.
    USE THIS TOOL FOR: Hard numbers, statistics, counts, and aggregations.
    Queries the live PostgreSQL database directly via SQL.
    """
    try:
        return ask_database_analyst(question)
    except Exception as e:
        return f"❌ Analyst Error: {str(e)}"

@mcp.tool()
def consult_agent_effort(question: str = "") -> str:
    """
    How much did the AGENTS cost — tokens, calls and model time, per card or per project.
    USE THIS TOOL FOR: "how many tokens did PLRS-99 use", "what has the whole PLRS project
    cost", "which card was the most expensive", "which agent burns the most tokens".

    Reads agent_token_usage (the same table behind the Grafana token dashboard) with fixed
    aggregations — no SQL is generated, so the same question always returns the same number.
    Every answer states how much of the spend carries a ticket key, because untagged tool and
    sync calls are real cost that no card is charged for.

    Args:
        question: free text. A card key ("PLRS-99") gives the per-agent breakdown for that
                  card; a project name ("PLRS") gives the project total, the per-agent split
                  and the heaviest cards; empty gives every project.
    """
    try:
        from core.tools.effort_ops import report_agent_effort
        return report_agent_effort(question)
    except Exception as e:
        return f"❌ Effort Error: {str(e)}"

@mcp.tool()
def create_dashboard(request: str) -> str:
    """
    Create or update a Grafana dashboard from a plain-language request.
    USE THIS FOR: visualizing the knowledge base — test pass-rate, coverage, story
    points, effort, PRs over time. Apollo writes read-only SQL over the analytics
    tables, EXECUTES it to prove it works, then builds the dashboard and returns the URL.

    Args:
        request: e.g. "bar chart of pass vs fail per run", "story points per ticket".
    """
    try:
        from core.tools.grafana_ops import create_dashboard_from_request
        res = create_dashboard_from_request(request)
        if res.get("success"):
            return f"✅ {res.get('message')}\n📊 {res.get('url')}\nuid: {res.get('dashboard_uid')}"
        return f"❌ Could not create dashboard: {res.get('error')}"
    except Exception as e:
        return f"❌ Dashboard Error: {str(e)}"

@mcp.tool()
def consult_technical_architecture(question: str, epic_key: str = None) -> str:
    """
    Ask Apollo's Tech Lead.
    USE THIS TOOL FOR: Source code queries, functions, files, and code dependencies.
    Queries the Neo4j Graph Database to find how code components interact.
    Keywords: function, file, code, script, calls, dependency
    epic_key (optional): pass an epic (e.g. 'DECO-1', 'PLRS-1') to scope results to that
    project's code only — always use it when the graph holds more than one project.
    Every row is labeled with its epic either way.
    """
    try:
        return ask_tech_lead(question, epic_key=epic_key)
    except Exception as e:
        return f"❌ Tech Lead Error: {str(e)}"

# ==============================================================================
# 🧪 NEW QA TOOLS
# ==============================================================================

@mcp.tool()
def consult_ticket_comments(issue_key: str, limit: int = 15) -> str:
    """
    Read the COMMENTS on a Jira ticket, live from Jira (not the KB cache).
    USE THIS TOOL FOR: reading replies/updates posted on a card — cross-project answers
    (e.g. Olympus's resolution notes on SCRUM cards) live in comments, which ticket sync
    does NOT capture. Ordered oldest→newest with author and timestamp.
    issue_key: e.g. 'SCRUM-45'. limit: max comments to return (default 15).
    """
    try:
        from core.tools.jira_ops import get_issue_comments
        return get_issue_comments(issue_key, limit=limit)
    except Exception as e:
        return f"❌ Comments Error: {str(e)}"


@mcp.tool()
def consult_qa_test_cases(query_text: str, issue_key: str = None) -> str:
    """
    Ask Apollo's QA Manager to find Test Cases or Test Scripts.
    USE THIS TOOL FOR: Semantic search for QA test designs (CSV), Robot Framework scripts,
    or finding test scenarios related to specific concepts (e.g., 'payment failure').
    issue_key (optional): pass a Jira key (e.g. 'SCRUM-30') to restrict results to that
    ticket's test cases only — always use it when the user names a ticket.
    """
    try:
        return search_test_cases_by_vector(query_text, issue_key=issue_key)
    except Exception as e:
        return f"❌ QA Search Error: {str(e)}"

@mcp.tool()
def trace_code_impact_analysis(target: str, top_k: int = 5, epic_key: str = None) -> str:
    """
    Ask Apollo to trace the real dependency graph for impact analysis.
    USE THIS TOOL FOR: "What breaks if I change X?", "Who calls X?", "Which tests guard X?",
    "Which code implements SCRUM-30?" — walks actual CALLS/IMPLEMENTS/VALIDATES edges
    (exact graph traversal, not semantic search).
    target: a function/class name, a keyword (e.g. 'checkout'), or a Jira ticket key (e.g. 'SCRUM-30').
    epic_key (optional): scope the trace to one project's code (e.g. 'DECO-1') — generic
    names appear in every project otherwise. Every row is labeled with its epic either way.
    """
    try:
        return trace_code_impact(target, top_k=top_k, epic_key=epic_key)
    except Exception as e:
        return f"❌ Impact Trace Error: {str(e)}"

@mcp.tool()
def check_test_execution_results(issue_key: str, limit: int = 3) -> str:
    """
    Ask Apollo for actual TEST EXECUTION RESULTS of a Jira ticket (from Jenkins CI runs).
    USE THIS TOOL FOR: "Did SCRUM-30's tests pass?", "latest run results", "which TC failed and why",
    pass/fail history with build numbers and error messages.
    NOT for test design or coverage percentage — use consult_qa_test_cases / check_test_automation_coverage.
    """
    try:
        return get_test_results(issue_key, limit=limit)
    except Exception as e:
        return f"❌ Test Results Error: {str(e)}"

@mcp.tool()
def check_test_automation_coverage(issue_key: str) -> str:
    """
    Ask Apollo's QA Manager to check test automation coverage for a Jira Ticket.
    USE THIS TOOL FOR: Knowing how many test cases exist and what percentage are automated (e.g., 'SCRUM-30').
    """
    try:
        return get_ticket_automation_coverage(issue_key)
    except Exception as e:
        return f"❌ Coverage Check Error: {str(e)}"

# ==============================================================================

@mcp.tool()
def sync_jira_ticket(issue_key: str) -> str:
    """
    Start syncing a specific Jira ticket to the Knowledge Graph (Neo4j & Vector DB).
    (ASYNC) Returns a Job ID immediately. Use this when the user wants to update/read a ticket.

    Correct sync order: epic → tickets → code. Ticket sync also backfills IMPLEMENTS edges
    against code already in the graph when the ticket text names a function or file verbatim.
    """
    job_id = str(uuid.uuid4())[:8]

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "type": "sync_ticket",
            "target": issue_key,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, "sync_ticket", {"issue_key": issue_key})
    )
    thread.daemon = True
    thread.start()

    return (
        f"🚀 Sync Started! Job ID: {job_id}\n"
        f"Target: {issue_key}\n\n"
        f"I am processing this in the background. Please wait a moment, "
        f"then use `check_job_status('{job_id}')` to see the result."
    )

@mcp.tool()
def check_job_status(job_id: str) -> str:
    """
    Check the status of a background job (e.g., Sync Jira) using its Job ID.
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
        return f"⏳ Job {job_id} is still running... (Started at {start_time})"
    elif status == "COMPLETED":
        return f"✅ Job {job_id} COMPLETED!\n\nResult:\n{result}\n\n" + job_process.describe("Apollo", job_id)
    elif status == "FAILED":
        return f"❌ Job {job_id} FAILED.\nError: {error}\n\n" + job_process.describe("Apollo", job_id)
    elif status == "CANCELLED":
        return f"🚫 Job {job_id} was cancelled."

    return f"Job {job_id} status: {status}"


@mcp.tool()
def cancel_job(job_id: str) -> str:
    """
    Request cancellation of a running Apollo background job.
    The current sync step will finish before the job stops (best-effort cancellation).

    Args:
        job_id: The Job ID returned by any async tool (sync_jira_ticket, sync_codebase_async, etc.).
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

    return f"🚫 Job {job_id} cancelled — its process was stopped."

@mcp.tool()
def sync_code_file(file_path: str, epic_key: str = "") -> str:
    """
    Sync a single source code file to the Knowledge Graph (Neo4j & Vector DB) (ASYNC).
    This is useful for CI/CD pipelines or when you only need to sync one specific code file.

    Correct sync order: epic → tickets → code. If the epic has no child tickets in the graph
    yet, the result carries a warning — IMPLEMENTS links appear once tickets are synced
    (ticket sync backfills them). Supported: see SUPPORTED_EXTENSIONS in tools/sync_code_pipeline.py
    (incl. .gd); anything else answers
    "ยังไม่รองรับนามสกุลนี้" instead of a misleading skip.
    Args:
        file_path: Absolute path to the source code file to sync.
        epic_key: The Jira Epic ticket ID to bind this code to (e.g., PLRS-1) — required, no default.
    """
    job_id = f"codefile-{str(uuid.uuid4())[:6]}"

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "type": "sync_code_file",
            "target": file_path,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, "sync_code_file", {
            "file_path": file_path,
            "epic_key": epic_key
        })
    )
    thread.daemon = True
    thread.start()

    return (
        f"🚀 Code File Sync Started! Job ID: {job_id}\n"
        f"Target Code File: {file_path}\n"
        f"Target Epic: {epic_key}\n\n"
        f"I am processing this code file in the background. "
        f"Please use `check_job_status('{job_id}')` to monitor the progress."
    )

@mcp.tool()
def sync_recent_code_updates(repo_path: str, hours: int = 24, epic_key: str = "") -> str:
    """
    Sync all source code files modified within the last N hours (ASYNC).
    USE THIS TOOL WHEN: You need to update the graph with recently changed code files in a repository.
    Args:
        repo_path: Absolute path to the local git repository.
        hours: Number of hours to look back (e.g., 24).
        epic_key: The Jira Epic ticket ID (e.g., PLRS-1) — required, no default.
    """
    job_id = f"recentcode-{str(uuid.uuid4())[:6]}"

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "type": "sync_recent_code",
            "target": f"Last {hours}h in {repo_path}",
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, "sync_recent_code", {
            "repo_path": repo_path,
            "hours": hours,
            "epic_key": epic_key
        })
    )
    thread.daemon = True
    thread.start()

    return (
        f"🚀 Recent Code Sync Started! Job ID: {job_id}\n"
        f"Scanning Repo: {repo_path}\n"
        f"Looking back: {hours} hours\n"
        f"Target Epic: {epic_key}\n\n"
        f"Processing in the background. Use `check_job_status('{job_id}')` to monitor."
    )


@mcp.tool()
def sync_recent_updates(hours: int = 24) -> str:
    """
    Sync all Jira tickets updated within the last N hours (ASYNC).
    Use this to refresh the entire knowledge base for a specific period.
    """
    job_id = f"batch-{str(uuid.uuid4())[:6]}"

    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "type": "sync_recent",
            "hours": hours,
            "status": "PENDING",
            "start_time": time.strftime("%H:%M:%S"),
            "cancel_event": cancel_event,
        }

    thread = threading.Thread(
        target=background_worker,
        args=(job_id, "sync_recent", {"hours": hours})
    )
    thread.daemon = True
    thread.start()

    return (
        f"🔄 Batch Sync Started! Job ID: {job_id}\n"
        f"Scanning updates for the last {hours} hours...\n"
        f"Use `check_job_status('{job_id}')` to see the summary of synced tickets."
    )

# 5. Run Server
if __name__ == "__main__":
    threading.Thread(target=_preload, daemon=True).start()
    # 🔥 Warm-up model เบื้องหลัง — pod ใหม่ cold start เกิน timeout ของ query_qwen
    # (daemon thread เพื่อไม่ block MCP stdio initialization)
    # import ของ warm-up (core.config → network_fix, llm_client) ย้ายเข้าไปในเธรดด้วย:
    # เดิม main thread ต้องรอ import ~4 วินาทีก่อนถึง mcp.run() ซึ่งนับรวมอยู่ในเวลาที่ host
    # รอ initialize — เธรดคือที่ของงานช้าอยู่แล้ว ตัว warm-up ทำงานเหมือนเดิมทุกอย่าง
    def _warmup():
        try:
            _PRELOAD_DONE.wait(timeout=180)  # ห่วงโซ่หนักถูก preload แล้ว — import ข้างล่างสั้น
            with _IMPORT_LOCK:
                from core.llm_client import warmup_ollama
            warmup_ollama(agent_name="Apollo")
        except Exception as _warmup_err:
            print(f"⚠️ Warmup thread failed to start: {_warmup_err}", file=sys.stderr)

    threading.Thread(target=_warmup, daemon=True).start()

    mcp.run()