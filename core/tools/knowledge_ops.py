import logging
import json
from typing import Any
from knowledge_base.database import SessionLocal, init_db
from knowledge_base.models import JiraKnowledge
from knowledge_base.database import SessionLocal
from knowledge_base.models import JiraKnowledge
import re # ✅ เพิ่ม import re

init_db()
logger = logging.getLogger("KnowledgeOps")


# ✅ เพิ่มฟังก์ชันใหม่: อ่านจาก SQL
def get_knowledge_from_sql(issue_key: str) -> str:
    session = SessionLocal()
    try:
        knowledge = session.query(JiraKnowledge).filter(JiraKnowledge.issue_key == issue_key).first()
        if not knowledge:
            return None

        return f"""
        📌 [SQL Source] Ticket: {knowledge.issue_key}
        Summary: {knowledge.summary}
        Status: {knowledge.status}
        Logic: {knowledge.business_logic}
        Tech Spec: {knowledge.technical_spec}
        """
    except Exception as e:
        return None
    finally:
        session.close()

# เพิ่ม parameter: issue_type (default="Task")
# เพิ่ม parameter: issue_type (default="Task") และ assignee, story_point
def save_knowledge(issue_key: str, summary: str, status: str, business_logic: str, technical_spec: Any,
                   test_scenarios: Any, issue_type: str = "Task", parent_key=None, issue_links=None,
                   assignee: str = None, story_point: float = None, epic_key: str = None, epic_name: str = None,  #  [NEW]  4  in 
                   ticket_data: dict = None, extracted_data: dict = None, embedding_vector: list = None,
                   raw_text: str = None, chunks: list = None) -> str:
    """
    บันทึกความรู้ลง Database (รองรับ issue_type เพื่อกัน Error NotNull)
    """
    session = SessionLocal()
    try:
        # Auto-fix: แปลง List/Dict เป็น String
        if isinstance(technical_spec, (list, dict)):
            technical_spec = json.dumps(technical_spec, indent=2, ensure_ascii=False)

        if isinstance(test_scenarios, (list, dict)):
            test_scenarios = json.dumps(test_scenarios, indent=2, ensure_ascii=False)

        # 1. Update SQL
        knowledge = session.query(JiraKnowledge).filter(JiraKnowledge.issue_key == issue_key).first()
        if not knowledge:
            knowledge = JiraKnowledge(issue_key=issue_key)

        knowledge.summary = summary
        knowledge.status = status
        knowledge.issue_type = issue_type
        knowledge.parent_key = parent_key
        knowledge.issue_links = issue_links
        knowledge.business_logic = business_logic
        knowledge.technical_spec = str(technical_spec)
        knowledge.test_scenarios = str(test_scenarios)

        # [NEW] บันทึกค่าลงคอลัมน์ใหม่ใน Database
        knowledge.assignee = assignee
        # Handle story_point conversion safely
        if story_point is None or story_point == '':
            knowledge.story_point = None
        else:
            try:
                knowledge.story_point = float(story_point)
            except (ValueError, TypeError):
                knowledge.story_point = None
        knowledge.epic_key = epic_key
        knowledge.epic_name = epic_name
        # the column's name is a promise: WHEN Jira was last read for this card. onupdate alone
        # fires only when another field changed, so a re-sync of an unchanged card kept a months-old
        # stamp and a freshness check against Jira could not tell current from stale (11 Nov 2026)
        from sqlalchemy import func
        knowledge.last_synced_at = func.now()

        session.add(knowledge)
        session.commit()

        # ==========================================
        # 2. Update Graph & Vector (Neo4j) - แทนที่ ChromaDB
        # ==========================================
        from core.tools.neo4j_ops import sync_ticket_to_graph, sync_unstructured_to_graph

        graph_status = ""
        # 2.1 เซฟข้อมูลพื้นฐาน (Structured Data)
        if ticket_data:
            sync_ticket_to_graph(ticket_data)
            graph_status += "[Graph Nodes OK] "

        # 2.2 เซฟข้อมูลเชิงลึกและ Vector (Unstructured Data)
        if extracted_data:
            sync_unstructured_to_graph(issue_key, extracted_data, embedding_vector, raw_text,
                                       chunks=chunks)
            graph_status += "[Graph Vector OK]"

        # 2.3 SCRUM-41/43(b): ตั๋วที่เอ่ยชื่อฟังก์ชัน/ไฟล์ตรงๆ ผูก IMPLEMENTS กับโค้ดที่อยู่ใน
        # กราฟแล้วทันที — ปิดรูรั่ว "sync โค้ดก่อนตั๋ว แล้ว edge หายเงียบ" จากฝั่งตั๋ว
        from core.tools.neo4j_ops import backfill_implements_from_text
        ticket_text = " ".join(str(x or "") for x in (
            summary, business_logic, technical_spec, test_scenarios, raw_text))
        n_linked = backfill_implements_from_text(issue_key, parent_key, ticket_text)
        if n_linked:
            graph_status += f"[IMPLEMENTS backfill: {n_linked}]"

        return f"✅ Knowledge Saved for {issue_key} (Type: {issue_type}) | {graph_status}"

    except Exception as e:
        session.rollback()
        return f"❌ Error saving knowledge: {e}"
    finally:
        session.close()