# -*- coding: utf-8 -*-
"""SCRUM-50: เส้นความรู้ต้องเห็นเอกสาร (.md → doc_section) ไม่ใช่แค่ตั๋ว + ทุกคำตอบต้องมี reference

ที่มา (22 ส.ค. 2026): DecoLens ถาม "DecoLens คืออะไร" ผ่าน consult_knowledge_base แล้วไม่เจอ
ทั้งที่ PRODUCT.md ตอบได้เต็มใบ — เพราะไฟล์ .md กลายเป็น CodeNode ไปนั่งใน index ของโค้ด
ส่วน ask_guru ค้น chunk_embedding ซึ่งมีแต่ :Chunk ที่มาจากตั๋วล้วน (วัดแล้ว: Chunk 919 ตัว
มาจากไฟล์ 0 ตัว) ⇒ คนถามต้องรู้ล่วงหน้าว่าคำตอบอยู่ไฟล์ไหนถึงจะเลือกเครื่องมือถูก

graph tier ใช้ node ZZDOC-* ที่สร้างแล้วลบทิ้งเสมอ
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

from core.tools.neo4j_ops import DOC_NODE_TYPES, search_doc_knowledge, search_knowledge_graph

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


print("== which node types count as 'documentation' ==")
check("doc_section is in scope", "doc_section" in DOC_NODE_TYPES)
check("module headers are NOT (they are code knowledge, and they displaced a ticket in testing)",
      "module" not in DOC_NODE_TYPES)

from neo4j import GraphDatabase

DIM = 1024
QUERY = [1.0] + [0.0] * (DIM - 1)
TICKET_V = [1.0, 0.30] + [0.0] * (DIM - 2)   # ตั๋วอยู่ไกลกว่าเอกสารเล็กน้อย
DOC_V = [1.0, 0.05] + [0.0] * (DIM - 2)      # เอกสารใกล้คำถามที่สุด
MODULE_V = [1.0, 0.01] + [0.0] * (DIM - 2)   # หัวไฟล์ใกล้ที่สุด — ต้องยังไม่ถูกเลือก

driver = GraphDatabase.driver(settings.NEO4J_URI,
                              auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))

WIPE = ("MATCH (n) WHERE n.id STARTS WITH 'ZZDOC' OR n.chunk_id STARTS WITH 'ZZDOC' "
        "OR n.node_id STARTS WITH 'ZZDOC' OR n.file_path STARTS WITH 'ZZDOC' DETACH DELETE n")


def seed(s):
    s.run(WIPE)
    s.run("MERGE (e:Ticket {id:'ZZDOCP-1'}) SET e.summary='epic', e.status='To Do', e.type='Epic'")
    # ตั๋วปกติของโปรเจกต์
    s.run("MERGE (t:Ticket {id:'ZZDOCP-2'}) SET t.summary='a normal ticket', t.status='To Do', t.type='Story' "
          "MERGE (c:Chunk {chunk_id:'ZZDOCP-2::full'}) SET c.text='ticket body', c.embedding=$v "
          "MERGE (t)-[:HAS_CHUNK]->(c)", v=TICKET_V)
    # ตั๋วสำรองอีกสองใบ: ด่าน "เอกสารห้ามเบียดตั๋ว" จะวัดได้จริงก็ต่อเมื่อ *มี* ตั๋วให้เบียด
    # ถ้ามีตั๋วใบเดียว ช่องที่เหลือไม่ได้ถูกแย่งไปจากใคร มันว่างอยู่เฉยๆ (แก้พร้อม MVPitch 25 ส.ค.)
    for n, jitter in ((3, 0.35), (4, 0.40)):   # ไกลกว่า ZZDOCP-2 (0.30) — มันต้องยังชนะ
        s.run(f"MERGE (t:Ticket {{id:'ZZDOCP-{n}'}}) SET t.summary='ticket {n}', t.status='To Do', t.type='Story' "
              f"MERGE (c:Chunk {{chunk_id:'ZZDOCP-{n}::full'}}) SET c.text='body {n}', c.embedding=$v "
              f"MERGE (t)-[:HAS_CHUNK]->(c)", v=[TICKET_V[0], jitter] + list(TICKET_V[2:]))
    # เอกสาร .md ของโปรเจกต์เดียวกัน
    s.run("MERGE (d:CodeNode {node_id:'ZZDOC/PRODUCT.md::Overview'}) "
          "SET d.name='Overview', d.type='doc_section', d.file_path='ZZDOC/PRODUCT.md', "
          "    d.ai_summary='what the product is' "
          "MERGE (dc:CodeChunk {chunk_id:'ZZDOC/PRODUCT.md::Overview::0'}) "
          "SET dc.text='the product turns a room photo into buyable furniture', dc.embedding=$v "
          "MERGE (d)-[:HAS_CHUNK]->(dc) "
          "MERGE (e:Ticket {id:'ZZDOCP-1'}) MERGE (d)-[:BELONGS_TO]->(e)", v=DOC_V)
    # หัวไฟล์โค้ด — ใกล้ที่สุด แต่ต้องไม่ถูกดึงเข้าเส้นความรู้
    s.run("MERGE (m:CodeNode {node_id:'ZZDOC/pipeline.py'}) "
          "SET m.name='pipeline.py', m.type='module', m.file_path='ZZDOC/pipeline.py', "
          "    m.ai_summary='module header' "
          "MERGE (mc:CodeChunk {chunk_id:'ZZDOC/pipeline.py::0'}) "
          "SET mc.text='module header text', mc.embedding=$v "
          "MERGE (m)-[:HAS_CHUNK]->(mc) "
          "MERGE (e:Ticket {id:'ZZDOCP-1'}) MERGE (m)-[:BELONGS_TO]->(e)", v=MODULE_V)
    # เอกสารของ "อีกโปรเจกต์" — ใช้ทดสอบว่า scope ยังคุมเส้นเอกสารด้วย
    s.run("MERGE (d:CodeNode {node_id:'ZZDOC/OTHER.md::Overview'}) "
          "SET d.name='Other overview', d.type='doc_section', d.file_path='ZZDOC/OTHER.md', "
          "    d.ai_summary='other project doc' "
          "MERGE (dc:CodeChunk {chunk_id:'ZZDOC/OTHER.md::Overview::0'}) "
          "SET dc.text='other project documentation', dc.embedding=$v "
          "MERGE (d)-[:HAS_CHUNK]->(dc) "
          "MERGE (e:Ticket {id:'ZZDOCQ-1'}) SET e.type='Epic', e.summary='other epic', e.status='To Do' "
          "MERGE (d)-[:BELONGS_TO]->(e)", v=DOC_V)


try:
    with driver.session() as s:
        seed(s)
    time.sleep(3)  # vector index ตามหลัง write เล็กน้อย

    print("== documentation reaches the knowledge line ==")
    with_docs = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP", include_docs=True)
    check("a .md section is returned", "PRODUCT.md" in with_docs)
    check("its section name is shown", "Overview" in with_docs)

    print("== the old behaviour is still available and unchanged ==")
    without = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP", include_docs=False)
    check("include_docs=False returns tickets only", "PRODUCT.md" not in without)
    check("...and the ticket is still there", "ZZDOCP-2" in without)

    print("== module headers stay out of the knowledge line ==")
    check("the nearest node overall is a module header, and it is NOT returned",
          "pipeline.py" not in with_docs)

    print("== scoping applies to documents too ==")
    check("another project's document does not leak in", "OTHER.md" not in with_docs)
    other = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCQ", include_docs=True)
    check("...and scoping to that project returns its document instead",
          "OTHER.md" in other and "PRODUCT.md" not in other)

    print("== every answer carries a reference the user can open ==")
    check("document rows carry their file path", "🔗 Reference: ZZDOC/PRODUCT.md" in with_docs)
    check("ticket rows carry a browsable Jira link",
          "🔗 Reference:" in without and "/browse/ZZDOCP-2" in without)

    print("== one section split into chunks returns ONE row (round-8 dup bug) ==")
    with driver.session() as s:
        # หัวข้อเดียว 2 chunk (เนื้อเต็ม + เศษหัวข้อ) — เคสจริงรอบแปดของ DecoLens:
        # "Capabilities and Constraints" โผล่สองแถว กินช่องผลค้นจนตั๋วเหลือช่องเดียว
        s.run("MERGE (d:CodeNode {node_id:'ZZDOC/DUP.md::Twice'}) "
              "SET d.name='Twice', d.type='doc_section', d.file_path='ZZDOC/DUP.md', "
              "    d.ai_summary='dup section' "
              "MERGE (c1:CodeChunk {chunk_id:'ZZDOC/DUP.md::Twice::0'}) "
              "SET c1.text='full body of the section', c1.embedding=$v1 "
              "MERGE (c2:CodeChunk {chunk_id:'ZZDOC/DUP.md::Twice::1'}) "
              "SET c2.text='## Twice', c2.embedding=$v2 "
              "MERGE (d)-[:HAS_CHUNK]->(c1) MERGE (d)-[:HAS_CHUNK]->(c2) "
              "MERGE (e:Ticket {id:'ZZDOCP-1'}) MERGE (d)-[:BELONGS_TO]->(e)",
              v1=[1.0, 0.04] + [0.0] * (DIM - 2), v2=[1.0, 0.06] + [0.0] * (DIM - 2))
    time.sleep(3)
    rows = search_doc_knowledge(QUERY, top_k=5, project_key="ZZDOCP")
    twice_rows = [b for _s, b in rows if '"Twice"' in b]
    check("the two-chunk section appears exactly once", len(twice_rows) == 1)
    check("...and the surviving row is the best-scoring chunk (the full body, not the stub)",
          bool(twice_rows) and "full body of the section" in twice_rows[0])

    print("== docs are capped so they cannot crowd out tickets (round-8 crowd bug) ==")
    # มีตั๋วใกล้คำถาม 3 ใบ และเอกสาร 2 ใบ (PRODUCT + DUP) — top_k=3 ต้องเหลือเอกสารไม่เกิน 1 แถว
    merged = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP", include_docs=True)
    check("at most one document row in a top-3 answer", merged.count("📄 Document:") <= 1)
    check("...and the answer is actually full (tickets took the other slots)",
          merged.count("🎯 Ticket:") + merged.count("📄 Document:") == 3)

    # ── SCRUM-65: เลนโค้ด ─────────────────────────────────────────────────
    # เอกสารบอกว่าระบบ *ควร* ทำงานยังไง ส่วนบั๊กคือช่องว่างระหว่าง "ควร" กับ "จริง"
    # คำถาม "ทำไมถึงพัง" จึงตอบจากเอกสารไม่ได้ ต้องเห็นโหนดโค้ด
    print("== โหนดโค้ดเข้าถึงได้จากเส้นความรู้ (SCRUM-65) ==")
    with driver.session() as s:
        s.run("MERGE (f:CodeNode {node_id:'ZZDOC/bookings.py::LOCK_TTL_SEC'}) "
              "SET f.name='LOCK_TTL_SEC', f.type='constant', f.file_path='ZZDOC/bookings.py', "
              "    f.ai_summary='เพดานเวลาถือ soft lock', f.lineno=12, f.end_lineno=12 "
              "MERGE (fc:CodeChunk {chunk_id:'ZZDOC/bookings.py::LOCK_TTL_SEC::0'}) "
              "SET fc.text='LOCK_TTL_SEC = 900  # ปล่อยช่องคืนถ้าไม่จ่ายใน 15 นาที', fc.embedding=$v "
              "MERGE (f)-[:HAS_CHUNK]->(fc) "
              "MERGE (e:Ticket {id:'ZZDOCP-1'}) MERGE (f)-[:BELONGS_TO]->(e)",
              v=[1.0, 0.03] + [0.0] * (DIM - 2))
    time.sleep(3)
    coded = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP", include_docs=True,
                                   question_text="soft lock ถือได้กี่นาที")
    check("a code node reaches the knowledge line at all", "LOCK_TTL_SEC" in coded)
    check("...and it is labelled Code, not Document (คนอ่านต้องแยกออกว่ามาจากไหน)",
          "🧩 Code:" in coded)
    check("...with a line reference into the file", "ZZDOC/bookings.py:12" in coded)
    # ตั๋ว *ใบไหน* ได้ช่องขึ้นกับ reranker (เนื้อตั๋วในกองทดสอบไม่ต่างกันเชิงความหมาย)
    # สิ่งที่ต้องคงเสมอคือ "เลนตั๋วยังได้ช่อง" ไม่ใช่ "ต้องเป็นใบนี้"
    check("the ticket lane still holds its own slot", "🎯 Ticket: ZZDOCP-" in coded)
    check("code has its own cap — it does not take the whole answer",
          coded.count("🧩 Code:") <= max(1, 3 // 3))

    from core.tools.neo4j_ops import CODE_NODE_TYPES  # noqa: E402
    check("doc lane and code lane do not overlap (คนละเพดาน ต้องไม่ซ้อนกัน)",
          not (set(CODE_NODE_TYPES) & set(DOC_NODE_TYPES)))
    check("module headers stay out of BOTH lanes (เหตุผลเดิมของ SCRUM-50)",
          "module" not in CODE_NODE_TYPES and "module" not in DOC_NODE_TYPES)
    check("include_docs=False ยังปิดทั้งสองเลน (สัญญาเดิมของผู้เรียก)",
          "LOCK_TTL_SEC" not in search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP",
                                                       include_docs=False))

    print("== ช่องที่ตั๋วเติมไม่เต็ม ต้องตกเป็นของเอกสาร ไม่ใช่ปล่อยว่าง ==")
    # MVPitch 25 ส.ค.: โปรเจกต์มีตั๋วใบเดียวแต่โค้ด/เอกสาร 1,230 โหนด — เพดาน 1/3 แบบตายตัว
    # ทำให้ top_k=5 คืนผลจริงแค่ 2 แถว ทั้งที่คำตอบรออยู่ในเอกสาร เพดานมีไว้กันเบียด ไม่ใช่กันเต็ม
    with driver.session() as s:
        for n in (2, 3, 4):
            s.run(f"MATCH (t:Ticket {{id:'ZZDOCP-{n}'}})-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c")
    time.sleep(3)
    thin = search_knowledge_graph(QUERY, top_k=3, project_key="ZZDOCP", include_docs=True)
    check("no ticket left to compete, so documents fill the empty slots",
          thin.count("📄 Document:") >= 2)
    check("...still never more rows than asked for",
          thin.count("🎯 Ticket:") + thin.count("📄 Document:") <= 3)
    check("tickets keep their slot", "ZZDOCP-2" in merged)

    print("== the doc line is fail-open ==")
    # ส่ง embedding ผิดมิติให้เส้นเอกสารพัง แล้วต้องไม่ทำให้คำตอบจากตั๋วหายไปด้วย
    broken = search_doc_knowledge([0.1, 0.2], top_k=3, project_key="ZZDOCP")
    check("a broken doc search returns nothing instead of raising", broken == [])

finally:
    with driver.session() as s:
        s.run(WIPE)
    driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
