import logging
import re
from core.ticket_key import TICKET_KEY
import os
import sys
import uuid
import time
import threading
from typing import Dict, Any, List
import core.network_fix

# ✅ Core Modules (Lightweight Imports)
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.config import settings
from core.tool_result import is_success_output
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input
from core.tools.jira_ops import get_recently_updated_issues, get_jira_issue
from core.tools.neo4j_ops import sync_ticket_to_graph, search_code_graph, search_test_cases_by_vector, get_ticket_automation_coverage, trace_code_impact, get_test_results

from tools.sync_code_pipeline import run_full_sync_pipeline
from tools.sync_jira_pipeline import sync_ticket_to_knowledge_base, sync_recent_tickets

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Apollo] %(message)s')
logger = logging.getLogger("ApolloAgent")
os.environ["ANONYMIZED_TELEMETRY"] = "False"


def sync_codebase_to_graph(epic_key: str = "", target_directory: str = None) -> str:
    """
    Scans the codebase, updates AI summaries, and maps code to Jira tickets in Neo4j.
    """
    from core.config import settings
    from tools.sync_code_pipeline import run_full_sync_pipeline

    if not target_directory:
        # Derive project root from this file's location (cross-platform)
        _project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        target_directory = _project_root

    logger.info(f"🔄 Apollo starting Codebase Sync for Epic '{epic_key}' at path: {target_directory}")

    try:
        run_full_sync_pipeline(target_directory, epic_key)
        return f" Codebase successfully synced to Knowledge Graph (Epic: {epic_key})."
    except Exception as e:
        logger.error(f" Failed to sync codebase: {e}")
        return f" Failed to sync codebase: {e}"


# ==============================================================================
# APOLLO SPECIFIC TOOLS
# ==============================================================================

_CACHED_DB = None
_CACHED_DB_LOCK = threading.Lock()

def get_db_connection():
    global _CACHED_DB
    if _CACHED_DB is None:
        with _CACHED_DB_LOCK:
            if _CACHED_DB is None:
                from langchain_community.utilities import SQLDatabase
                _CACHED_DB = SQLDatabase.from_uri(
                    settings.DATABASE_URI,
                    sample_rows_in_table_info=0,
                    # test_runs/test_case_results มาจาก tools/sync_test_results.py (Jenkins push)
                    # jira_status_history/ticket_cycle_times มาจาก tools/sync_status_history.py
                    # agent_token_usage เขียนโดย core/llm_client ทุก call — เป็นตารางเดียวกับที่
                    # Grafana token dashboard ใช้ ที่ขาดไปจาก list นี้ทำให้ Apollo ตอบคำถาม
                    # "การ์ดใบนี้ใช้ token เท่าไหร่" ไม่ได้ทั้งที่ข้อมูลอยู่ตรงหน้า (เจอ 2026-08-04)
                    # ตัวเลขที่ถามบ่อยมี consult_agent_effort ตอบแบบ fixed query อยู่แล้ว —
                    # ตารางนี้เปิดไว้สำหรับคำถามที่ยังไม่มีรายงานสำเร็จรูป
                    # OLY-68 (1 Jan 2027): the records the home page shows were out of reach — gate
                    # verdicts, security findings, perf runs, the vulnerability KB's results and the
                    # daily project metrics. All read-only (tool.sql_read_only).
                    include_tables=['jira_knowledge', 'test_runs', 'test_case_results',
                                    'jira_status_history', 'ticket_cycle_times',
                                    'agent_token_usage', 'gate_verdicts', 'security_findings',
                                    'perf_runs', 'vuln_exposures', 'vuln_rounds', 'vuln_proofs',
                                    'project_daily_metrics'],
                    view_support=True  # ticket_cycle_times เป็น VIEW
                )
    return _CACHED_DB


def _sanitized_db_target() -> str:
    """DATABASE_URI แบบตัดรหัสผ่าน — reference ต้องบอกว่ารันกับ DB ไหน แต่ห้ามหลุด credential"""
    try:
        from sqlalchemy.engine.url import make_url
        url = make_url(settings.DATABASE_URI)
        return url.render_as_string(hide_password=True)
    except Exception:
        return "(database)"


def _sql_reference_block(executed_queries: list) -> str:
    """SCRUM-52: ท้ายคำตอบ SQL ทุกใบ — DB ปลายทาง + query ทุกตัวที่รันจริงตามลำดับ
    ผู้ใช้ copy ไปรันซ้ำแล้วต้องได้เลขเดียวกัน นี่คือความหมายของ 'พิสูจน์ได้' สำหรับเส้นนี้
    (query ถูกบันทึกตอนรันจริง ไม่ใช่ให้ LLM เล่าย้อนหลัง — LLM เล่าย้อนอาจแต่ง)"""
    if not executed_queries:
        return ""
    lines = [f"🔗 Reference (รันซ้ำเพื่อพิสูจน์ได้) — DB: {_sanitized_db_target()}"]
    lines += [f"   [{i}] {q}" for i, q in enumerate(executed_queries, 1)]
    return "\n".join(lines)


def ask_database_analyst(question: str) -> str:
    """
    Expert on Data & Statistics.
    Queries the live application database using SQL.
    (Manual Execution with Advanced Prompting)
    """
    from langchain_community.utilities import SQLDatabase
    from core.llm_client import query_qwen_with_retry
    from core.tools import sql_guard
    import re

    logger.info(f" Analyst querying: {question}")

    try:
        # 1. Connect DB
        # ใส่ include_tables=['...'] ถ้าต้องการลดขนาด Schema
        app_db = get_db_connection()

        # 2. ดึง Schema
        database_schema = app_db.get_table_info()

        # 3. Setup Prompt — ReAct หลายรอบ: Inspect ก่อนได้ แล้วต้องเดินต่อจนถึง Final Answer
        forced_prompt = (
            f"Role: You are an Intelligent SQL Data Analyst.\n"
            f"Goal: Answer the user's question accurately using the PostgreSQL database.\n\n"
            f" LIVE DATABASE SCHEMA:\n"
            f"{database_schema}\n\n"
            f" CRITICAL INSTRUCTIONS:\n"
            f"1. **Format**: You MUST use the standard ReAct format, ONE action per turn:\n"
            f"   Thought: [Your reasoning]\n"
            f"   Action: sql_db_query\n"
            f"   Action Input: [SQL Query ONLY]\n"
            f"   After each query you will receive an Observation with the result.\n"
            f"2. **Termination**: When (and only when) you have the data to answer the question,\n"
            f"   reply with:\n"
            f"   Final Answer: [direct answer to the user's question, with the numbers]\n"
            f"   Do NOT stop at an exploratory query — keep going until you can compute the answer.\n"
            f"3. **No Chatting**: Start directly with 'Thought:' (or 'Final Answer:' when done).\n"
            f"4. **NO MARKDOWN**: Do NOT wrap the SQL in ```sql ... ``` or ` ... `. \n"
            f"   - WRONG: ```sql SELECT * FROM table ``` \n"
            f"   - RIGHT: SELECT * FROM table \n\n"
            f" THINKING PROTOCOL (Must follow):\n"
            f"1. **Analyze Intent**: Does the user want to Count? List? Sum? or Check details?\n"
            f"2. **Identify Table**: Look for the most relevant table based on keywords.\n"
            f"3. **Inspect Data (Crucial)**: Run `SELECT DISTINCT column FROM table LIMIT 10` first if filtering by text.\n"
            f"4. **Execute Final Query**: Generate the specific SQL, then give the Final Answer.\n\n"
            f" DOMAIN RULE (test results): test_runs.infra_failure=true means the run died from an\n"
            f" environment problem (DB down, connections refused) BEFORE the tests really ran.\n"
            f" Such runs are history, never a verdict: any 'latest result', pass-rate, or\n"
            f" 'did the tests pass' query MUST filter WHERE NOT infra_failure, and if you skipped\n"
            f" a flagged run, say so in the Final Answer.\n\n"
            f"Question: {question}\n\n"
            f"Let's think step by step.\n"
        )

        messages = [
            {"role": "user", "content": forced_prompt}
        ]

        MAX_SQL_STEPS = 5
        last_query, last_result = "", ""
        # SCRUM-52: reference ของคำตอบ SQL = ทุก query ที่รันจริง ไม่ใช่แค่ตัวสุดท้าย —
        # คำตอบมักประกอบจากหลายรอบ (inspect ค่าก่อน แล้วค่อยนับ) โชว์ตัวสุดท้ายตัวเดียว
        # ผู้ใช้รันซ้ำแล้วอาจได้ไม่ครบเรื่อง ต้องเห็นทางเดินทั้งเส้นถึงจะพิสูจน์ได้
        executed_queries = []

        for sql_step in range(MAX_SQL_STEPS):
            logger.info(f" Analyst step {sql_step + 1}/{MAX_SQL_STEPS}...")
            raw_response = query_qwen_with_retry(messages, temperature=0.1, think=False)

            # ✅ จบงาน: LLM สรุปคำตอบแล้ว
            final_match = re.search(r"Final Answer:\s*(.*)", raw_response, re.DOTALL | re.IGNORECASE)
            if final_match:
                final_answer = final_match.group(1).strip()
                return (
                    f" **Database Analysis Result**:\n"
                    f"--------------------------------\n"
                    f" **Answer**: {final_answer}\n"
                    f"{_sql_reference_block(executed_queries)}"
                )

            # แกะ SQL จาก ReAct format (ตัดที่ขึ้นบรรทัด Observation/Thought ถัดไป ถ้า LLM เผลอแถม)
            sql_query = ""
            match = re.search(r"Action Input:\s*(.*?)(?:\n\s*(?:Observation|Thought|Action)\b|$)",
                              raw_response, re.DOTALL | re.IGNORECASE)
            if match:
                sql_query = match.group(1).strip()
            else:
                # Fallback: ถ้าหา Action Input ไม่เจอ ให้ลองหาคำว่า SELECT
                logger.warning(" ReAct format mismatch, trying to find raw SQL...")
                sql_matches = re.findall(r"(SELECT\s.*)", raw_response, re.DOTALL | re.IGNORECASE)
                if sql_matches:
                    sql_query = sql_matches[-1]
                else:
                    return f" Could not extract SQL from response:\n{raw_response}"

            # Cleaning (เผื่อ AI ดื้อใส่ Markdown มา)
            if "```" in sql_query:
                sql_query = sql_query.replace("```sql", "").replace("```", "").strip()
            sql_query = sql_query.split(";")[0]

            # ด่านอ่านได้เท่านั้น — เส้นนี้เคยเรียก app_db.run() กับ SQL ที่โมเดลแต่งสดๆ โดยไม่มีด่าน
            # อะไรเลย ขณะที่เส้น dashboard มีด่านอยู่แล้ว (29 ต.ค. 2026) ไม่หยุด ReAct loop แต่ส่ง
            # เหตุกลับไปเป็น Observation ให้โมเดลแก้เป็น SELECT เองในรอบถัดไป
            _why_not = sql_guard.reject_reason(sql_query)
            if _why_not:
                logger.warning(f" ปฏิเสธ SQL: {_why_not} | {sql_query[:200]}")
                result_str = f"SQL Rejected (read-only tool): {_why_not}"
            else:
                logger.info(f" Executing SQL: {sql_query}")
                try:
                    result_str = str(app_db.run(sql_query))
                except Exception as sql_err:
                    result_str = f"SQL Execution Error: {sql_err}"

            # ตัด Observation ไม่ให้บวม (กัน SELECT * ทั้งตาราง)
            if len(result_str) > 3000:
                result_str = result_str[:3000] + "\n...[TRUNCATED]..."

            last_query, last_result = sql_query, result_str
            executed_queries.append(sql_query)
            messages.append({"role": "assistant", "content": raw_response})
            messages.append({"role": "user", "content": f"Observation: {result_str}\n\n"
                                                        f"Continue. Reply with the next Thought/Action, "
                                                        f"or 'Final Answer:' if you can now answer the question."})

        # ครบโควตาแล้วยังไม่ Final Answer — คืนผล query ล่าสุดพร้อมบอกตรงๆ
        return (
            f" **Database Analysis Result** (reached {MAX_SQL_STEPS}-step limit without a final summary):\n"
            f"--------------------------------\n"
            f" **Last Query**: `{last_query}`\n"
            f" **Last Result**: {last_result}\n"
            f"{_sql_reference_block(executed_queries)}"
        )

    except Exception as e:
        logger.error(f" Critical Analyst Error: {e}")
        return f" System Error: {e}"


def ask_guru(question: str, project_key: str = None) -> str:
    """
    Expert on Business Logic & Jira Tickets.
    Uses Neo4j Graph + Vector Database for contextual search.
    project_key (SCRUM-49): จำกัดผลไว้ในโปรเจกต์เดียว รับได้ทั้ง "DECO" และ "DECO-1"
    """
    # [LAZY LOAD]
    from core.tools.knowledge_ops import get_knowledge_from_sql
    from core.tools.neo4j_ops import search_knowledge_graph
    from core.llm_client import get_text_embedding
    import re

    logger.info(f" Guru received: {question}")

    # Layer 1: The Sniper (Exact Match via Regex)
    ticket_pattern = rf"({TICKET_KEY})"
    matches = re.findall(ticket_pattern, question)

    if matches:
        logger.info(f" Direct Lookup IDs: {matches}")
        results = []
        for ticket_key in matches:
            data = get_knowledge_from_sql(ticket_key)
            if data:
                results.append(f" Ticket {ticket_key}:\n{data}")

        if results:
            return "\n---\n".join(results)

    # Layer 2: The Graph Librarian (Neo4j Vector Search)
    logger.info(" Fallback to Graph Semantic Search...")
    try:
        # 1. แปลงคำถามให้เป็น Vector ก่อน (ใช้ Nomic จาก Local)
        question_vector = get_text_embedding(question)
        if not question_vector:
            return "❌ Failed to generate embedding for the question."

        # 2. ค้นหาใน Neo4j
        graph_results = search_knowledge_graph(question_vector, top_k=3, project_key=project_key,
                                               question_text=question)

        # สัญญาณ "ไม่มีผล/พัง" ต้องอ่านจาก**หัวสตริง** ไม่ใช่ substring:
        #  - ผลลัพธ์จริงขึ้นต้นด้วย 🎯 เสมอ (search_knowledge_graph ประกอบเอง)
        #  - error/ผลว่างเป็นสตริงทั้งก้อนที่ขึ้นต้นด้วย ❌
        # ประวัติสองรอบของบรรทัดนี้: (1) มี.ค. อีโมจิถูก mangle เหลือช่องว่าง → `" " in ...` จริงเสมอ
        # → semantic ตายสนิท 5 เดือน (2) 22 ส.ค. คืนอีโมจิแล้วยังพัง เพราะ **เนื้อการ์ดจริงมี ❌
        # อยู่ข้างใน** (การ์ด DECO เขียนตาราง ✅/❌) → substring check ตีเนื้อหาดีเป็น error
        stripped = graph_results.strip()
        if not stripped or stripped.startswith("❌"):
            return " No info found in knowledge base."

        return f" Relevant Context from Graph:\n{graph_results}"

    except Exception as e:
        return f"❌ Search Error: {e}"


# ── SCRUM-46: ตาข่ายรับตอนค้นได้ศูนย์ ──────────────────────────────────────
# คอมเมนต์ในโค้ดส่วนใหญ่เป็นอังกฤษ แต่คนถามถามไทย — คำถามไทยล้วนที่ไม่มี identifier
# (รูปแบบที่คนถามบ่อยสุดตอนเพิ่งเข้าโปรเจกต์) เคยได้ "No relevant code chunk found" ซึ่งอ่านแล้ว
# เข้าใจผิดว่ากราฟไม่มีข้อมูล ทางแก้ที่เลือก (ตามการ์ด): จ่ายเฉพาะตอนพลาด — ผลเป็นศูนย์ + คำถาม
# มีอักษรไทย → แปลเป็นอังกฤษแล้วยิงซ้ำหนึ่งครั้ง พร้อมบอกตรงๆ ว่าผลมาจากคำแปล

_THAI_CHAR_RE = re.compile(r"[฀-๿]")


def _should_retry_with_translation(result_text: str, question: str) -> bool:
    # เทียบที่หัวสตริงด้วยเหตุผลเดียวกับ ask_guru — โค้ด/การ์ดที่ "พูดถึง" ข้อความนี้ไม่ควรถูกนับ
    # ว่าเป็นผลศูนย์ (substring check เคยทำ semantic ของ ask_guru ตายมาแล้ว)
    from core.tools.neo4j_ops import NO_CODE_RESULTS
    return (result_text or "").strip().startswith(NO_CODE_RESULTS) \
        and bool(_THAI_CHAR_RE.search(question or ""))


def _translate_question_for_search(question: str) -> str:
    """แปลคำถามเป็นอังกฤษเพื่อค้นซ้ำ — คืน "" เมื่อแปลไม่สำเร็จ (fail-open กลับไปใช้ผลศูนย์เดิม)"""
    from core.llm_client import query_qwen_with_retry
    messages = [
        {"role": "system", "content": (
            "Translate the user's question to English for searching an English-language "
            "codebase. Keep any code identifiers unchanged. Output ONLY the translation.")},
        {"role": "user", "content": question},
    ]
    try:
        translated = query_qwen_with_retry(messages, temperature=0.1, think=False).strip()
        # query_qwen รายงาน transport failure เป็น string "Error: ..." ไม่ raise — ต้องกรองเอง
        if not translated or translated.startswith("Error") or "❌" in translated \
                or _THAI_CHAR_RE.search(translated) or len(translated) > 500:
            return ""
        return translated
    except Exception:
        return ""


def ask_tech_lead(question: str, epic_key: str = None) -> str:
    """
    Expert on Source Code & Technical Dependencies.
    Uses Neo4j Graph Vector Search to find code functions and their relationships.
    epic_key (optional, SCRUM-42): scope results to one epic's code.
    """
    from core.llm_client import get_text_embedding
    logger.info(f"🔎 Tech Lead received: {question}" + (f" [epic: {epic_key}]" if epic_key else ""))

    try:
        question_vector = get_text_embedding(question)
        if not question_vector:
            return "❌ Failed to generate embedding for the question."

        graph_results = search_code_graph(question_vector, question_text=question, top_k=5,
                                          epic_key=epic_key)

        if _should_retry_with_translation(graph_results, question):
            translated = _translate_question_for_search(question)
            if translated:
                logger.info(f"🌐 zero results for Thai question — retrying with: {translated}")
                retry_vector = get_text_embedding(translated)
                if retry_vector:
                    from core.tools.neo4j_ops import NO_CODE_RESULTS
                    retry_results = search_code_graph(retry_vector, question_text=translated,
                                                      top_k=5, epic_key=epic_key)
                    if not retry_results.strip().startswith(NO_CODE_RESULTS):
                        return ("💻 Relevant Code Context from Graph:\n"
                                f"🌐 ค้นรอบแรกด้วยคำถามไทยไม่พบผล — ผลด้านล่างได้จากการค้นด้วย"
                                f"คำแปลอังกฤษ: \"{translated}\"\n{retry_results}")

        return f"💻 Relevant Code Context from Graph:\n{graph_results}"
    except Exception as e:
        return f"❌ Search Error: {e}"

# ==============================================================================
# 🧩 TOOLS REGISTRY
# ==============================================================================
# sync_codebase_to_graph นิยามไว้ข้างบน (บรรทัด ~28) — ตรงนี้เคยมี wrapper ใบที่สองซ้อนทับมันไว้
# ใบที่สองไม่มี default, ไม่มี fallback ไป AGENT_WORKSPACE และไม่มี try/except ผลคือ tool ที่
# โฆษณาว่า "ไม่ส่ง target_directory ก็ได้" ได้ "" ส่งต่อเข้า scan_codebase ซึ่ง log
# "❌ Path not found" แล้วคืน 0 โหนด แล้ว pipeline ปิดท้ายว่า SUCCESS — sync ที่ไม่ได้ sync อะไร

# หมายเหตุ: sync_ticket/sync_recent_tickets เคยหลุดจาก registry ตอน refactor (4c62082)
# ทำให้ prompt โฆษณา tool ที่ loop เรียกไม่ได้ — ห้ามลบออกโดยไม่แก้ prompt ให้ตรงกัน
def get_olympus_status(project: str = "") -> str:
    """What waits for a person, what is in flight and why, the headline numbers — the home page's data."""
    from core.olympus_facts import olympus_status
    return olympus_status(project)


def explain_olympus(topic: str) -> str:
    """How Olympus works — an agent, a gate, a word on a page — from its own docs, with file:line."""
    from core.olympus_facts import explain_olympus as _explain
    return _explain(topic)


def get_recent_failures(project: str = "", runs: int = 3) -> str:
    """The newest test runs that had red cases: which cases, when green again, what merged just before."""
    from core.olympus_facts import recent_failures
    return recent_failures(project, runs)


TOOLS = {
    "ask_guru": ask_guru,
    "ask_database_analyst": ask_database_analyst,
    "ask_tech_lead": ask_tech_lead,
    "search_test_cases_by_vector": search_test_cases_by_vector,
    "get_ticket_automation_coverage": get_ticket_automation_coverage,
    "trace_code_impact": trace_code_impact,
    "sync_ticket": sync_ticket_to_knowledge_base,
    "sync_recent_tickets": sync_recent_tickets,
    "sync_codebase_to_graph": sync_codebase_to_graph,
    "get_test_results": get_test_results,
    "get_olympus_status": get_olympus_status,
    "explain_olympus": explain_olympus,
    "get_recent_failures": get_recent_failures,
}


from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)


# Tools that WRITE the KB. A question asked from a page (a2a/ask.py sets APOLLO_READ_ONLY=1) only reads:
# a person asking "what is ONODE-110?" must not re-sync an epic's codebase as a side effect (OLY-68).
_WRITE_TOOLS = ("sync_ticket", "sync_recent_tickets", "sync_codebase_to_graph")


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    if tool_name in _WRITE_TOOLS and os.getenv("APOLLO_READ_ONLY") == "1":
        try:
            from core import guard_fires
            guard_fires.fired("tool.ask_read_only", outcome="block", agent="Apollo")
        except Exception:  # noqa: BLE001 — recording never decides
            pass
        return {"success": False, "output": f"Refused (read-only question): `{tool_name}` changes the knowledge "
                                            f"base, and a question asked from a page only reads. Answer from "
                                            f"what the KB holds now, and say if it may be out of date."}
    try:
        func = TOOLS[tool_name]
        raw_result = str(func(**args))
        is_success = is_success_output(raw_result)
        return {"success": is_success, "output": raw_result}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT
# ==============================================================================
def _load_skills() -> dict:
    """Routing rules (decision tree เลือก tool) อยู่ที่ agents/apollo/skills/*.md —
    แก้ keyword/ตัวอย่างการ route ได้โดยไม่แตะโค้ด ตามมาตรฐาน Athena V3
    Tool signatures และ response format ยังอยู่ในโค้ดเพราะผูกกับ TOOLS registry"""
    skills_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    skills = {}
    if os.path.isdir(skills_dir):
        for fname in os.listdir(skills_dir):
            if fname.endswith(".md"):
                with open(os.path.join(skills_dir, fname), encoding="utf-8") as f:
                    # normalize CRLF — git autocrlf บน Windows อาจแปลงไฟล์ตอน checkout
                    skills[fname] = f.read().replace("\r\n", "\n").strip()
    if not skills:
        raise RuntimeError(f"No skill files found in {skills_dir} — Apollo cannot build its system prompt.")
    return skills


_SKILLS = _load_skills()

# identity (agents/apollo/role.md body) + the generated role card — see core/roles.py
from core.roles import prompt_head as _prompt_head  # noqa: E402
_ROLE_HEAD = _prompt_head("Apollo")

SYSTEM_PROMPT = """
""" + _ROLE_HEAD + """

""" + _SKILLS["10-routing-rules.md"] + """

*** ⚠️ CRITICAL RULES ***
1. **ATOMICITY**: One tool per turn. Wait for result.
2. **JSON FORMAT**: No comments. Strict JSON.

*** 🛠️ TOOLS AVAILABLE ***
You are equipped with a hybrid architecture. You must choose the correct tool based on the user's intent:
1. `sync_ticket(issue_key)`
   - Use: When the user asks to update, ingest, or check the latest status of ONE specific Jira ticket into the Knowledge Graph.
2. `sync_recent_tickets(hours)`
   - Use: When the user asks to update the database with the latest changes, or scan for recent updates (e.g., "อัปเดตข้อมูลของวันนี้ให้หน่อย").
3. `ask_guru(question)`
   - Use: For "Contextual & Relationship" questions. 
   - Keywords: "ทำไม", "ใครทำ", "กระทบส่วนไหน", "ตั๋วไหนบล็อกอยู่", "สรุปเนื้อหา", "ความสัมพันธ์".
   - Target: Queries the Graph Database (Neo4j) and Vector Search for deep architectural context and ticket dependencies.
4. `ask_database_analyst(question)`
   - Use: STRICTLY for "Statistical & Quantitative" questions.
   - Keywords: "กี่ใบ", "รวมทั้งหมด", "สถิติ", "ความเร็ว (Velocity)", "จำนวน".
   - Target: Executes exact SQL queries via PostgREST for hard numbers and aggregations.
5. `task_complete(summary)`
   - Use: Provide the final human-readable answer after successfully retrieving data from the tools above.
6. `ask_tech_lead(question)`
   - Use: STRICTLY for queries about Source Code, Functions, Files, and Code Dependencies.
   - Keywords: "ฟังก์ชัน", "โค้ด", "ไฟล์", "เรียกใช้งาน", "code", "function", "file".
7. `search_test_cases_by_vector(query_text, issue_key=None)`
   - Use: STRICTLY for finding QA Test Cases, Test Designs, or Robot Scripts using AI semantic search.
   - Keywords: "test case", "test script", "ทดสอบ", "เทสเคส".
   - issue_key (optional): ALWAYS pass it when the user mentions a ticket (e.g. "SCRUM-30") — filters results to that ticket only, preventing cross-project matches.
8. `get_ticket_automation_coverage(issue_key)`
   - Use: STRICTLY for checking the test automation progress or coverage percentage for a specific Jira ticket.
   - Keywords: "coverage", "เปอร์เซ็นต์", "automate ไปกี่เคส".
9. `trace_code_impact(target)`
   - Use: For IMPACT ANALYSIS — "what breaks if I change X", "who calls X", "which tests guard X".
   - Keywords: "กระทบ", "impact", "trace", "dependencies", "ถ้าแก้", "what breaks".
   - target: function/class name, keyword (e.g. "checkout"), or ticket key (e.g. "SCRUM-30").
   - Walks real graph edges (CALLS in/out, IMPLEMENTS, VALIDATES) — exact, not semantic guess.
10. `get_test_results(issue_key)`
   - Use: STRICTLY for TEST EXECUTION RESULTS — pass/fail of actual runs from Jenkins CI.
   - Keywords: "ผลรัน", "ผลเทส", "test result", "pass", "fail", "รอบล่าสุด", "build".
   - Returns the latest runs (build number, when, per-TC status, error messages).
   - NOT for test design/coverage — use search_test_cases_by_vector or get_ticket_automation_coverage for those.

11. `get_olympus_status(project)`
   - Use: the STATE OF OLYMPUS NOW — what waits for a person, which card is running or stuck and why,
     delivered count, cost per card, whether the daemon and the regression are healthy.
   - Keywords: "รออะไร", "ค้าง", "กำลังวิ่ง", "ติด", "เงียบ", "ต้องทำอะไร", "waiting", "stuck", "status".
   - project: a Jira prefix (ONODE, OLY) or "" for the default.
12. `explain_olympus(topic)`
   - Use: HOW OLYMPUS WORKS — an agent (Themis, Athena…), a gate (ด่าน 0–3), a word on a page
     (ai-merged, stalled, CONTRACT, Covers, red team), why a rule exists.
   - Returns the paragraphs of Olympus's docs with `file:line` — cite them.
13. `get_recent_failures(project, runs)`
   - Use: PAST test runs that had red cases — "รอบที่ fail ล่าสุด", "เคยแดงเมื่อไหร่", "พังล่าสุดเพราะอะไร",
     "last failing run". The KB keeps every run; get_olympus_status shows only NOW, so it can never say
     that no failure is on record.
   - Returns each run's failed cases by card, when it was green again, and what merged on main just before
     (a lead to name as such, not proof of the cause).

RESPONSE FORMAT (JSON ONLY):
{ "action": "tool_name", "args": { ... } }
"""

# ==============================================================================
# 🧩 HELPER: PARSERS (Standardized)
# ==============================================================================
def extract_code_block(text: str) -> str:
    """Extract content from Markdown code blocks."""
    matches = re.findall(r"```\w*\n(.*?)```", text, re.DOTALL)
    if not matches: return ""
    for content in reversed(matches):
        cleaned = content.strip()
        if not ('"action":' in cleaned and '"args":' in cleaned):
            return cleaned
    return ""


# ==============================================================================
# 🚀 MAIN LOOP
# ==============================================================================
# =============================================================================
# 🧭 THE LOOP AS A GRAPH — shared runtime in core/loop_graph.py (every agent, 1 Nov 2026)
# =============================================================================
# The `for step in range(max_steps):` body below was lifted VERBATIM into _turn(); its exits
# became exceptions (Done / Halt / Next) and the state is packed back from locals in one place.
# A round halted by an external cause (LLM outage, token cap, crash, kill) resumes at the same
# turn: run_apollo_task(task, job_id=<old>, resume=True). See core/loop_graph.py.
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ('history', 'no_action_turns', 'max_no_action')
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("apollo", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    history = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task}
    ]

    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}

    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]

    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        # loop สั้น (15 steps) แต่ผล SQL/KB dump ต่อ step โตได้มาก — งบ 0.7×ctx กันหัวโดนตัด
        from core.history_trim import compact_history
        history = compact_history(history, agent="Apollo")
        try:
            # native tool-calling when APOLLO_TOOL_MODE=native (core/tool_schema.py) — the reply
            # still arrives as one {"action": …} text, so nothing below changes
            from core.tool_schema import native_tools
            content = query_qwen_with_retry(history, agent="Apollo", think=False,
                                            tools=native_tools("Apollo", TOOLS))
        except LLMQueryError as e:
            print(f"❌ LLM query failed after retries: {e}")
            raise Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Apollo: {content[:100]}...")
        content_cleaned = sanitize_json_input(content)
        tool_calls = _extract_all_jsons(content_cleaned)

        if not tool_calls:
            if "task_complete" not in content and "action" not in content:
                print(f"ℹ️ Apollo Answer: {content}")
                history.append({"role": "assistant", "content": content})
            else:
                history.append({"role": "assistant", "content": content})
            # NO-PROGRESS CAP (loop.no_action_cap) — Apollo was the one loop without it: a prose
            # answer appended with no reply after it made the next call continue the same message,
            # until all 15 steps were gone. Re-ask with the way out; end at the cap with the last
            # reply attached, since for Apollo a prose answer is usually the answer itself.
            no_action_turns += 1
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the round "
                      f"rather than re-asking until max_steps.")
                raise Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action "
                           f"JSON. Last reply:\n{content[:2000]}")
            history.append({"role": "user", "content": (
                "No action JSON found. If that was your answer, deliver it: "
                '{"action": "task_complete", "args": {"summary": "<the answer>"}}. '
                "Otherwise call exactly one tool as a JSON object.")})
            raise Next()
        no_action_turns = 0

        step_outputs = []
        task_finished = False

        for tool_call in tool_calls:
            action = tool_call.get("action")
            args = tool_call.get("args", {})

            if action == "task_complete":
                task_finished = True
                result = args.get("summary", "Done")
                step_outputs.append(f"Task Completed: {result}")
                break

            if action not in TOOLS:
                step_outputs.append(f"❌ Error: Tool '{action}' not found.")
                continue

            print(f"🔧 Executing: {action}")
            res_data = run_tool("Apollo", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)
            result = res_data["output"]
            print(f"📄 Result: {result[:200]}..." if len(result) > 200 else f"📄 Result: {result}")
            step_outputs.append(f"Tool Output ({action}): {result}")
            break

        if task_finished:
            print(f"\n✅ APOLLO RESPONSE: {result}")
            raise Done(result)

        history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": "\n".join(step_outputs)})
    except Done as d:
        st["done"] = True
        st["result"] = d.value
    except Halt as h:
        st["halted"] = str(h)
        _advance = False
    except Next:
        pass
    finally:
        pack_locals(st, locals(), _STATE_KEYS, step, _advance)

    return st


def run_apollo_task(task: str, max_steps: int = 15, job_id: str = None,
                    resume: bool = False, follow_up: str = ""):
    if settings.CURRENT_AGENT_NAME != "Apollo":
        settings.CURRENT_AGENT_NAME = "Apollo"

    if not job_id:
        job_id = f"apollo_{uuid.uuid4().hex[:8]}"
    print(f"🏛️ Launching Apollo (Knowledge Guru)...")
    print(f"📋 Question/Task: {task}")

    # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
    final = _run_loop(agent="apollo", job_id=job_id, max_steps=max_steps, task=task,
                      state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                      initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                      resume_hint=f"run_apollo_task(task, job_id={job_id!r}, resume=True)")
    if "refused" in final:
        return final["refused"]
    if final.get("done"):
        return final.get("result")
    if final.get("halted"):
        return None
    print("❌ FAILED: Max steps reached.")
    return "❌ Apollo failed to complete the task within the maximum number of steps."


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_apollo_task(sys.argv[1])
    else:
        run_apollo_task("How many users are registered?")
