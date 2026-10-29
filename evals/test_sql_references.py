# -*- coding: utf-8 -*-
"""SCRUM-52: คำตอบจากเส้น SQL (ask_database_analyst) ต้องมี reference ที่รันซ้ำได้

ความหมายของ 'พิสูจน์ได้' ของเส้นนี้: ผู้ใช้เห็น DB ปลายทาง + query ทุกตัวที่รันจริงตามลำดับ
copy ไปรันเองแล้วได้เลขเดียวกัน — query ถูกบันทึกตอนรันจริง ไม่ใช่ให้ LLM เล่าย้อนหลัง

ไม่แตะ LLM/DB จริง: stub ทั้ง query_qwen_with_retry และ SQLDatabase
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import agents.apollo.agent as apollo_agent
import core.llm_client as llm_client

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


class FakeDB:
    def __init__(self):
        self.executed = []

    def get_table_info(self):
        return "CREATE TABLE drivers (id int, status varchar);"

    def run(self, sql):
        self.executed.append(sql)
        return "[('active',), ('banned',)]" if "DISTINCT" in sql else "[(42,)]"


def run_analyst(llm_turns):
    """เรียก ask_database_analyst โดย stub LLM (ตอบตามคิว) และ DB ปลอม"""
    fake_db = FakeDB()
    turns = iter(llm_turns)

    orig_db, orig_llm = apollo_agent.get_db_connection, llm_client.query_qwen_with_retry
    apollo_agent.get_db_connection = lambda: fake_db
    llm_client.query_qwen_with_retry = lambda messages, **kw: next(turns)
    try:
        return apollo_agent.ask_database_analyst("how many active drivers"), fake_db
    finally:
        apollo_agent.get_db_connection = orig_db
        llm_client.query_qwen_with_retry = orig_llm


print("== the multi-step trail is the reference, not just the last query ==")
out, db = run_analyst([
    "Thought: inspect first\nAction: sql_db_query\nAction Input: SELECT DISTINCT status FROM drivers LIMIT 10",
    "Thought: now count\nAction: sql_db_query\nAction Input: SELECT count(*) FROM drivers WHERE status='active'",
    "Final Answer: There are 42 active drivers.",
])
check("answer text survives", "42 active drivers" in out)
check("reference block present", "🔗 Reference" in out)
check("EVERY executed query appears, in order",
      "[1] SELECT DISTINCT status FROM drivers LIMIT 10" in out
      and "[2] SELECT count(*) FROM drivers WHERE status='active'" in out)
check("the trail matches what the DB actually executed",
      db.executed == ["SELECT DISTINCT status FROM drivers LIMIT 10",
                      "SELECT count(*) FROM drivers WHERE status='active'"])
check("names the target database", "DB:" in out)
check("...without leaking the password",
      "password" not in out.lower().replace("hide_password", "")
      and (settings.DATABASE_URI.split("@")[0].split("//")[-1].split(":")[-1] not in out
           if "@" in settings.DATABASE_URI and ":" in settings.DATABASE_URI.split("@")[0] else True))

print("== an immediate Final Answer (no SQL run) gets no invented reference ==")
out, db = run_analyst(["Final Answer: I already know: none."])
check("no reference block when nothing was executed", "🔗 Reference" not in out)
check("...and truly nothing ran", db.executed == [])

print("== the step-limit fallback also carries the trail ==")
out, db = run_analyst([
    "Thought: q\nAction: sql_db_query\nAction Input: SELECT DISTINCT status FROM drivers LIMIT 10"
] * 5)
check("limit-reached answer still shows the reference block",
      "🔗 Reference" in out and "[5]" in out)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
