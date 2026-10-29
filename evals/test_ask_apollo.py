# -*- coding: utf-8 -*-
"""SCRUM-58: ask_apollo — ประตูถามกลับของ Hephaestus/Athena

หลัก: คำถามที่มี ticket key ต้องได้ requirement+DESIGN+DEPLOY ของใบนั้น; คำถามปลายเปิดต้องผ่าน
reranker (ส่ง question_text) — และ kwargs เพี้ยนๆ ที่ LLM ชอบส่ง ต้องไม่ทำ key หล่นเงียบ
(เคยเกิดจริง: PLRS-13 ถามแล้วได้ WM-23 เพราะ key หล่นแล้ว degrade เป็น semantic search)
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hephaestus"

import core.tools.apollo_client as ac
import core.tools.knowledge_ops as ko

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


SQL_CALLS = []
orig_sql = ko.get_knowledge_from_sql


def sql_stub(key):
    SQL_CALLS.append(key)
    return f"[{key}] knowledge body" if not key.endswith("-DEPLOY") else None


print("== ticket key -> requirement + DESIGN (+DEPLOY variant looked up) ==")
ko.get_knowledge_from_sql = sql_stub
try:
    out = ac.ask_apollo("what does PLRS-97 require?")
    check("requirement body returned", "[PLRS-97] knowledge body" in out)
    check("design record included automatically", "[PLRS-97-DESIGN]" in out)
    check("deploy variant was looked up too", "PLRS-97-DEPLOY" in SQL_CALLS)

    print("== kwargs ที่ LLM ชอบส่งเพี้ยน ต้องไม่ทำ key หล่น ==")
    SQL_CALLS.clear()
    out = ac.ask_apollo(**{"query": "design_contract", "issue_key": "PLRS-13"})
    check("split kwargs merged (key survives)", "[PLRS-13]" in out)
    SQL_CALLS.clear()
    out = ac.ask_apollo(**{"query": "design_contract", "params": {"issue_key": "PLRS-26"}})
    check("nested params flattened (key survives)", "[PLRS-26]" in out)
    out = ac.ask_apollo()
    check("no question at all -> instructive error", out.startswith("Error:"))
finally:
    ko.get_knowledge_from_sql = orig_sql

print("== open question (no key) -> semantic fallback WITH the reranker engaged ==")
import core.llm_client as lc
import core.tools.neo4j_ops as no

SEARCHES = []
orig_embed = lc.get_text_embedding
orig_search = no.search_knowledge_graph
ko.get_knowledge_from_sql = lambda k: None
try:
    lc.get_text_embedding = lambda q: [0.0] * 1024

    def search_spy(vec, top_k=3, question_text=None, **kw):
        SEARCHES.append({"top_k": top_k, "question_text": question_text})
        return "graph context here"

    no.search_knowledge_graph = search_spy
    out = ac.ask_apollo("where is the soft-lock TTL rule enforced?")
    check("fallback answered from the graph", "graph context here" in out)
    check("question_text passed -> reranker will be consulted (SCRUM-53 wiring)",
          SEARCHES and SEARCHES[0]["question_text"] == "where is the soft-lock TTL rule enforced?")

    no.search_knowledge_graph = lambda *a, **k: ""
    out = ac.ask_apollo("something nobody knows")
    check("nothing found -> tells the agent to name a ticket key", "ticket key" in out)
finally:
    lc.get_text_embedding = orig_embed
    no.search_knowledge_graph = orig_search
    ko.get_knowledge_from_sql = orig_sql

print("== ทั้งสอง agent มี tool นี้ลงทะเบียนจริง + skill สอน ask-don't-guess ==")
import importlib

for agent_name, mod_name, skill in (
        ("Hephaestus", "agents.hephaestus.agent", "agents/hephaestus/skills/20-core-philosophy.md"),
        ("Athena", "agents.athena.agent", "agents/athena/skills/10-core-philosophy.md")):
    settings.CURRENT_AGENT_NAME = agent_name
    mod = importlib.import_module(mod_name)
    check(f"{agent_name}: ask_apollo in TOOLS", "ask_apollo" in getattr(mod, "TOOLS", {}))
    text = " ".join(open(os.path.join(ROOT, skill), encoding="utf-8").read().split())
    check(f"{agent_name}: skill carries ASK, DON'T GUESS", "ASK, DON'T GUESS" in text)
    check(f"{agent_name}: skill caps the budget (no per-step chatter)", "a couple of calls" in text)

print("== ถามผิดเครื่องมือ (git/ไฟล์/workspace) -> ชี้ verb ที่ถูก ไม่ตอบครึ่งๆ ==")
import core.tools.apollo_client as ac2

ko.get_knowledge_from_sql = lambda k: "[should not be reached]"
try:
    for q in ("What is the current git status of the qa-automation-repo_Athena workspace?",
              "What files exist in the qa-automation-repo_Athena workspace? List them",
              "Show me the git log for SCRUM-37.csv",
              "What is the exact content of the SCRUM-37.csv file that was delivered?"):
        out = ac2.ask_apollo(q)
        check(f"redirected: {q[:38]}…", out.startswith("❌ Wrong tool"))
    check("...names list_files / read_file", "list_files" in out and "read_file" in out)

    print("== คำถามเรื่อง ticket/contract ยังทำงานปกติ ==")
    ko.get_knowledge_from_sql = sql_stub
    ac2._ASK_CACHE.clear()
    SQL_CALLS.clear()
    out1 = ac2.ask_apollo("design contract for PLRS-97")
    check("real KB question still answered", "[PLRS-97]" in out1)

    print("== ถามซ้ำคำถามเดิม -> คืนคำตอบเดิมพร้อมบอกว่าซ้ำ (ไม่เผา step ไปเรื่อยๆ) ==")
    SQL_CALLS.clear()
    out2 = ac2.ask_apollo("design contract for PLRS-97")
    check("repeat is answered from cache (no new KB lookup)", SQL_CALLS == [])
    check("...says plainly that it was already asked", out2.startswith("ℹ️ You already asked this"))
    check("...and still carries the same content", "[PLRS-97]" in out2)

    print("== คำถามใหม่ยังไปค้นจริง ==")
    SQL_CALLS.clear()
    ac2.ask_apollo("design contract for PLRS-99")
    check("a different question does hit the KB", SQL_CALLS != [])
finally:
    ko.get_knowledge_from_sql = orig_sql
    ac2._ASK_CACHE.clear()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
