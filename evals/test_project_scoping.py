# -*- coding: utf-8 -*-
"""SCRUM-49: consult_knowledge_base ต้องกรองผลไว้ในโปรเจกต์เดียวได้

ที่มา: DecoLens สอบรอบหก (22 ส.ค. 2026) แล้วเจอ PLRS-91 / PLRS-73 / PLRS-74 (โปรเจกต์ที่จอดรถ)
ติดมาใน 3 อันดับแรกของคำถาม DecoLens — พิธี bge-m3 ตัดเส้นข้าม epic ในกราฟไปแล้ว แต่ชั้น vector
retrieval ยังค้นข้ามทุกโปรเจกต์

graph tier ใช้ node ZZSCOPE-* ที่สร้างแล้วลบทิ้งเสมอ จึงรันบนกราฟจริงได้โดยไม่ทิ้งขยะ
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

from core.tools.neo4j_ops import project_prefix, search_knowledge_graph

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


print("== project_prefix accepts both shapes ==")
check("project key -> prefix", project_prefix("DECO") == "DECO-")
check("epic/ticket key -> same prefix", project_prefix("DECO-1") == "DECO-")
check("ticket deep in the project -> same prefix", project_prefix("deco-26") == "DECO-")
check("blank means no filter", project_prefix("") is None and project_prefix(None) is None)
check("prefix is anchored, so DECOY- cannot match DECO-",
      project_prefix("DECO") == "DECO-" and not "DECOY-1".startswith("DECO-"))

# ── graph tier ────────────────────────────────────────────────────────────────
from neo4j import GraphDatabase

DIM = 1024
# ทั้งสองกลุ่มต้องอยู่ "ใกล้คำถาม" พอที่จะติด candidate pool เหนือ chunk จริงอีก 900 กว่าตัวในกราฟ
# — ต่างกันแค่ว่ากลุ่มไหนใกล้กว่า (ครั้งแรกตั้ง FAR ให้ตั้งฉาก ผลคือมันตกนอก pool ตั้งแต่ต้น
# แล้ว eval แดงเพราะ fixture ไม่ใช่เพราะโค้ด)
QUERY = [1.0] + [0.0] * (DIM - 1)
NEARER = [1.0, 0.02] + [0.0] * (DIM - 2)   # โปรเจกต์อื่น — ตั้งใจให้ชนะคะแนน
OURS = [1.0, 0.20] + [0.0] * (DIM - 2)     # โปรเจกต์ที่ถาม — ใกล้รองลงมา

driver = GraphDatabase.driver(settings.NEO4J_URI,
                              auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))


def seed(session):
    session.run("MATCH (n) WHERE n.id STARTS WITH 'ZZSCOPE' OR n.chunk_id STARTS WITH 'ZZSCOPE' "
                "DETACH DELETE n")
    # ตั๋วโปรเจกต์อื่น (ZZSCOPEB) ตั้งใจให้ "ใกล้กว่า" ของโปรเจกต์ที่ถาม เพื่อพิสูจน์ว่าตัวกรอง
    # ทำงานจริง ไม่ใช่บังเอิญคะแนนช่วย — และให้มีหลายใบ เพื่อทดสอบ over-fetch ด้วย
    for i in range(6):
        session.run(
            "MERGE (t:Ticket {id: $tid}) SET t.summary=$s, t.status='To Do', t.type='Story' "
            "MERGE (c:Chunk {chunk_id: $cid}) SET c.text=$txt, c.embedding=$emb "
            "MERGE (t)-[:HAS_CHUNK]->(c)",
            tid=f"ZZSCOPEB-{i}", s="other project noise", cid=f"ZZSCOPEB-{i}::full",
            txt=f"other project chunk {i}", emb=NEARER)
    # ของโปรเจกต์ที่ถาม: ใบหนึ่งผูก epic ปกติ อีกใบเป็น "ลูกกำพร้า" ไม่มีเส้นถึง epic เลย
    session.run("MERGE (e:Ticket {id:'ZZSCOPEA-1'}) SET e.summary='epic', e.status='To Do', e.type='Epic'")
    session.run(
        "MERGE (t:Ticket {id:'ZZSCOPEA-2'}) SET t.summary='under the epic', t.status='To Do', t.type='Story' "
        "MERGE (e:Ticket {id:'ZZSCOPEA-1'}) MERGE (t)-[:HAS_PARENT]->(e) "
        "MERGE (c:Chunk {chunk_id:'ZZSCOPEA-2::full'}) SET c.text='child of the epic', c.embedding=$emb "
        "MERGE (t)-[:HAS_CHUNK]->(c)", emb=OURS)
    session.run(
        "MERGE (t:Ticket {id:'ZZSCOPEA-9'}) SET t.summary='orphan, no epic edge', t.status='To Do', t.type='Story' "
        "MERGE (c:Chunk {chunk_id:'ZZSCOPEA-9::full'}) SET c.text='orphan but still ours', c.embedding=$emb "
        "MERGE (t)-[:HAS_CHUNK]->(c)", emb=OURS)


try:
    with driver.session() as s:
        seed(s)
    time.sleep(3)  # vector index ตามหลัง write เล็กน้อย

    print("== scoping keeps other projects out ==")
    unscoped = search_knowledge_graph(QUERY, top_k=3)
    check("unscoped search does surface the other project (the reported leak)",
          "ZZSCOPEB" in unscoped)

    scoped = search_knowledge_graph(QUERY, top_k=3, project_key="ZZSCOPEA")
    check("scoped search returns nothing from the other project", "ZZSCOPEB" not in scoped)
    check("scoped search still returns our project's tickets", "ZZSCOPEA" in scoped)

    print("== over-fetch: filtering must not starve the result ==")
    # ของโปรเจกต์เราอยู่ลึกกว่าคู่แข่ง 6 ใบ — ถ้าไม่ over-fetch ก่อนกรอง ผลจะว่าง
    check("our two tickets survive even though 6 nearer chunks were filtered out",
          "ZZSCOPEA-2" in scoped and "ZZSCOPEA-9" in scoped)

    print("== the orphan case that rules out epic-level filtering ==")
    with driver.session() as s:
        reach = s.run("MATCH (t:Ticket {id:'ZZSCOPEA-9'}) "
                      "RETURN exists((t)-[:HAS_PARENT*1..4]->(:Ticket {id:'ZZSCOPEA-1'})) AS r"
                      ).single()["r"]
    check("orphan ticket genuinely has no path to the epic", reach is False)
    check("...yet project scoping still returns it (epic scoping would have dropped it)",
          "ZZSCOPEA-9" in scoped)

    print("== empty scoped result says which project it searched ==")
    none_left = search_knowledge_graph(QUERY, top_k=3, project_key="ZZNOSUCH")
    check("no-result message names the project", "ZZNOSUCH" in none_left
          and none_left.strip().startswith("❌"))

    print("== an unknown project must not silently fall back to everything ==")
    check("no other project leaked into the empty answer", "ZZSCOPEB" not in none_left)

finally:
    with driver.session() as s:
        s.run("MATCH (n) WHERE n.id STARTS WITH 'ZZSCOPE' OR n.chunk_id STARTS WITH 'ZZSCOPE' "
              "DETACH DELETE n")
    driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
