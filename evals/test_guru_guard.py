# -*- coding: utf-8 -*-
"""No-LLM checks for ask_guru's error guard — the line that ate every semantic answer.

The failure this guards: the guard was written as `if "❌" in graph_results` but the
emoji got mangled to a bare space in a March 2026 refactor (4c62082), turning the
condition into `" " in graph_results` — true for every non-empty result. The semantic
line of consult_knowledge_base answered "No info found" for EVERY question for five
months, invisible because Layer 1 (ticket-ID → SQL) served most queries and code
questions went through consult_technical_architecture instead. Found 2026-08-22 when
DecoLens hit the semantic line directly.

Stubs get_text_embedding + search_knowledge_graph + the SQL layer (ask_guru imports
them lazily inside the function, so patching module attributes is enough).

    python evals/test_guru_guard.py
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"

# knowledge_ops connects to Postgres at import time — ask_guru only needs one name from
# it, and Layer 1 is skipped for questions without a ticket key, so a stub module keeps
# this eval runnable with every backend down.
_fake_kops = types.ModuleType("core.tools.knowledge_ops")
_fake_kops.get_knowledge_from_sql = lambda key: None
sys.modules["core.tools.knowledge_ops"] = _fake_kops

from agents.apollo import agent as apollo_agent  # noqa: E402
import core.llm_client as llm_client  # noqa: E402
import core.tools.neo4j_ops as neo4j_ops  # noqa: E402

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


SEEN = {}


def run_guru(question, embedding, graph_result, project_key=None):
    """Call ask_guru with both lazily-imported deps stubbed.

    stub รับ **kwargs ด้วย เพราะเคยพลาดมาแล้ว: ตอนเพิ่ม project_key ให้ของจริง stub ที่รับแค่
    (vec, top_k) ทำให้ทุกเคสแดงด้วย TypeError ที่ถูกกลืนใน except ของ ask_guru
    """
    orig_embed = llm_client.get_text_embedding
    orig_search = neo4j_ops.search_knowledge_graph
    SEEN.clear()

    def fake_search(vec, top_k=3, **kwargs):
        SEEN.update(kwargs)
        return graph_result

    llm_client.get_text_embedding = lambda text, model=None: embedding
    neo4j_ops.search_knowledge_graph = fake_search
    try:
        return apollo_agent.ask_guru(question, project_key=project_key)
    finally:
        llm_client.get_text_embedding = orig_embed
        neo4j_ops.search_knowledge_graph = orig_search


NORMAL = ("🎯 Ticket: DECO-3 (Status: Done)\n"
          "📌 Summary: rider rules\n"
          "📖 Details: RIDER_AREA must stay at 0.15 because ...")

print("== the March regression: ordinary results must come back ==")
out = run_guru("ทำไม RIDER_AREA ห้ามเกิน 0.126", [0.1] * 1024, NORMAL)
check("result containing spaces (i.e. any real text) is NOT eaten as an error",
      "Relevant Context" in out and "DECO-3" in out)
check("and is not reported as 'No info found'", "No info found" not in out)

print("== real errors still short-circuit ==")
out = run_guru("anything", [0.1] * 1024, "❌ Graph Search Error: boom")
check("❌-marked search error → 'No info found'", "No info found" in out)

out = run_guru("anything", [0.1] * 1024, "")
check("empty result → 'No info found'", "No info found" in out)

out = run_guru("anything", [], NORMAL)
check("empty embedding → embedding failure message, marked ❌",
      "Failed to generate embedding" in out and "❌" in out)

print("== the August regression: ❌ INSIDE real content is not an error ==")
# นี่คือเคสจริงที่หลุดรอบแรก: การ์ด DECO เขียนตาราง ✅/❌ ในเนื้อ requirement ⇒ ผลค้นที่ถูกต้อง
# มี ❌ ปนอยู่เป็นปกติ การเช็คแบบ substring จึงตีเนื้อหาดีเป็น error (เส้น semantic ตายทั้งเส้น)
CONTENT_WITH_CROSS = (
    "🎯 Ticket: DECO-9 (Status: To Do)\n"
    "📌 Summary: R-08 · ย่านของห้องน้ำ\n"
    "📖 Details: เก้าอี้สตูลจริง ❌ ไม่ได้หมุด · ตู้ในห้องน้ำ ✅ ได้หมุด\n"
    "ผู้ใช้ดึงกลับเองได้ด้วย lasso")
out = run_guru("ทำไมเก้าอี้สตูลไม่ได้หมุด", [0.1] * 1024, CONTENT_WITH_CROSS)
check("content that merely CONTAINS ❌ is returned, not eaten",
      "Relevant Context" in out and "DECO-9" in out)
check("...and is not reported as 'No info found'", "No info found" not in out)

out = run_guru("anything", [0.1] * 1024, "  \n❌ No relevant context found in Graph.")
check("error string with leading whitespace still short-circuits", "No info found" in out)

print("== the same trap in the translation-retry guard ==")
from core.tools.neo4j_ops import NO_CODE_RESULTS

check("code chunk that quotes the no-results phrase is NOT treated as zero results",
      apollo_agent._should_retry_with_translation(
          f"💻 code:\n# guard returns {NO_CODE_RESULTS} when empty", "ทำไมถึงว่าง") is False)
check("an actual zero-result reply still triggers the Thai retry",
      apollo_agent._should_retry_with_translation(NO_CODE_RESULTS, "ทำไมถึงว่าง") is True)

print("== project scope is handed down to the search (SCRUM-49) ==")
out = run_guru("ทำไมเก้าอี้สตูลไม่ได้หมุด", [0.1] * 1024, NORMAL, project_key="DECO-1")
check("ask_guru forwards project_key to search_knowledge_graph",
      SEEN.get("project_key") == "DECO-1")
check("...and the answer still comes back", "Relevant Context" in out)

out = run_guru("anything", [0.1] * 1024, NORMAL)
check("no scope given → no filter forced on the search", SEEN.get("project_key") is None)

print("== ticket-key questions never reach the semantic layer ==")
out = run_guru("what is DECO-99 about", [0.1] * 1024, NORMAL)
check("Layer 1 miss on unknown key still falls through to graph (sanity)",
      "Relevant Context" in out)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
