import logging
import os
import re
from core.ticket_key import TICKET_KEY
from neo4j import GraphDatabase
from core.config import settings
import json
from core.llm_client import get_text_embedding

logger = logging.getLogger("Neo4jOps")

# SCRUM-43(b): names this short (go, run, id, key...) appear in prose by accident — the same
# length guard search_code_graph already applies to its keyword basket (size > 3).
_MIN_IDENT_LEN = 4

# SCRUM-45: a name the exact-match finds in MORE tickets than this is prose, not a citation —
# 'pipeline' hit 13 DECO cards because the word appears in ordinary Thai/English sentences.
# Exact-match exists for SPECIFIC mentions; ambiguity is the semantic mapper's job.
MAX_IMPLEMENTS_PER_NODE = 5

# 12 Nov 2026 (match_code_identifiers): a name more nodes than this define is no pointer, and a
# plain word (Done, main, load) is a pointer only when written as code
_MAX_SAME_NAME = 2
_PLAIN_WORD = re.compile(r"^[A-Za-z][a-z]*$")


def semantic_linkable(name: str, ntype: str = "") -> bool:
    """May the AI mapper link this node by meaning alone? Not a plain word (`main`, `update`,
    `setup`, `read`, `page`) and not an imports block: a hand check of 50 AI links (DECO + MVPIT,
    12 Nov 2026) found 11 of the 13 wrong ones were such names — every card "needs" a main or an
    update — and only 3 of the 37 right ones. They still link when a card names them AS CODE
    (match_code_identifiers)."""
    return bool(name) and ntype != "imports" and not _PLAIN_WORD.match(name)

# สัญญาข้อความ "ค้นแล้วได้ศูนย์" ของ search_code_graph — SCRUM-46 ใช้ตัวนี้ตัดสินใจยิงซ้ำ
# ด้วยคำแปล อย่าเปลี่ยนข้อความโดยไม่ตามไปแก้ฝั่งที่เช็ค
NO_CODE_RESULTS = "❌ No relevant code chunk found in Graph."


def match_code_identifiers(text: str, nodes: list, scope_names: list | None = None) -> list:
    """Return node_ids whose function/class/constant NAME appears verbatim in text.

    SCRUM-43(b): a ticket that literally names `drop_riders` is authoritative — the link must
    not depend on semantic similarity getting lucky. Word-boundary matching keeps `guess_room`
    from firing on `guess_room_size`; a leading dot still counts as a boundary so
    `obj.drop_riders(...)` matches. Pure function so evals can hit it without Neo4j.

    Identifier-only, deliberately (SCRUM-45): the first version also matched file basenames,
    and DecoLens cards carry a "โค้ดที่รับผิดชอบ" section citing paths — every symbol in
    pipeline.py got IMPLEMENTS to every ticket naming that file (13 ใบต่อ node). A path names
    a FILE, not a function; linking a whole file's symbols through it turns the one question
    this graph exists to answer — "การ์ดนี้ทำที่โค้ดไหน" — into "ทุกที่" ซึ่งเท่ากับตอบไม่ได้.

    A name is a POINTER only when it points at one thing (12 Nov 2026). Olympus's own repo went in
    on 11 Nov and a sample of its code→OLY links was ~1 in 3 right: `main` is defined in dozens of
    files, so one card that says "main" linked every one of them (46 nodes sat at the 5-card cap);
    `Done`, `load`, `start`, `sync` are also ordinary words. So: a name defined by more than
    _MAX_SAME_NAME nodes in this scope matches nothing, and a plain single word (no `_`, digit or
    inner capital) matches only when the text writes it as code — `name`, name( or .name.

    nodes: dicts carrying node_id, name — the candidates. scope_names: the name of EVERY node of
    the scope (the epic); omitted = `nodes` is the whole scope. A caller holding a subset (only
    the unlinked nodes, one file) must pass it: counted over the subset, `main` (35 definitions in
    Olympus) looked unique and the 12 Nov per-file sync linked it to OLY-7 and OLY-37.
    """
    matched = []
    if not text:
        return matched
    from collections import Counter
    defined = Counter(str(x or "") for x in scope_names) if scope_names is not None         else Counter(str(n.get("name") or "") for n in nodes)
    for n in nodes:
        name = str(n.get("name") or "")
        if len(name) < _MIN_IDENT_LEN or not n.get("node_id") or defined[name] > _MAX_SAME_NAME:
            continue
        esc = re.escape(name)
        if _PLAIN_WORD.match(name):
            pattern = r"`" + esc + r"`|(?<![A-Za-z0-9_])" + esc + r"\s*\(|\." + esc + r"(?![A-Za-z0-9_])"
        else:
            pattern = r"(?<![A-Za-z0-9_])" + esc + r"(?![A-Za-z0-9_])"
        if re.search(pattern, text):
            matched.append(n["node_id"])
    return matched


_LINK_RANK = {"exact": 0, "commit": 1, "semantic": 2}
_LINK_TAG = {"exact": "the card names it", "commit": "its commits wrote it", "semantic": "AI guess, unverified"}


def format_links(links) -> str:
    """Code -> card links for an answer, evidence first, each saying where it came from (13 Nov 2026).
    The three sources had been ranked only when WRITING links; an answer showed an AI guess exactly
    like a card that names the code. links: [{"id", "src"}] (a bare id counts as an AI guess)."""
    seen = {}
    for x in links or []:
        tid, src = (x.get("id"), x.get("src")) if isinstance(x, dict) else (x, "semantic")
        if not tid:
            continue
        src = src if src in _LINK_RANK else "semantic"
        if tid not in seen or _LINK_RANK[src] < _LINK_RANK[seen[tid]]:
            seen[tid] = src
    if not seen:
        return "None"
    return ", ".join(f"{t} ({_LINK_TAG[src]})" for t, src in sorted(seen.items(), key=lambda kv: (_LINK_RANK[kv[1]], kv[0])))


def backfill_implements_from_text(issue_key: str, parent_key: str, text: str) -> int:
    """SCRUM-41 + SCRUM-43(b): after a ticket lands, link it to code that is ALREADY in the graph.

    Sync order used to be load-bearing: code synced before its ticket existed never got an
    IMPLEMENTS edge, silently. Running the exact-match against every CodeNode under the ticket's
    epic closes that hole from the ticket side — whichever of (code, ticket) arrives second now
    completes the pair. Returns the number of nodes linked; failures log and return 0 (enrichment
    must never sink a successful save).
    """
    if not parent_key:
        return 0
    try:
        with get_neo4j_driver() as driver:
            with driver.session() as session:
                # doc_section/module ไม่เข้าร่วม — heading กับชื่อไฟล์ไม่ใช่ identifier (SCRUM-45)
                # the parent of a <KEY>-DESIGN ticket is its CARD; the code is under the card's
                # epic (12 Nov 2026) — climb one level when the parent is not the epic
                rows = session.run(
                    "MATCH (p:Ticket {id: $epic}) OPTIONAL MATCH (p)-[:HAS_PARENT]->(gp:Ticket) "
                    "WITH CASE WHEN p.type = 'Epic' OR gp IS NULL THEN p ELSE gp END AS e "
                    "MATCH (c:CodeNode)-[:BELONGS_TO]->(e) "
                    "WHERE NOT coalesce(c.type, '') IN ['doc_section', 'module'] "
                    "OPTIONAL MATCH (c)-[r:IMPLEMENTS]->() "
                    "RETURN c.node_id AS node_id, c.name AS name, count(r) AS degree",
                    epic=parent_key)
                nodes = [r.data() for r in rows]
                matched = match_code_identifiers(text, nodes)
                # เพดานต่อ node: ชื่อที่สะสมลิงก์ถึงเพดานแล้วคือคำกำกวม — หยุดโต ให้ semantic ตัดสิน
                degree = {n["node_id"]: n["degree"] for n in nodes}
                capped = [m for m in matched if degree.get(m, 0) < MAX_IMPLEMENTS_PER_NODE]
                skipped = len(matched) - len(capped)
                if skipped:
                    logger.info(f"⚖️ backfill {issue_key}: ข้าม {skipped} node ที่ชนเพดาน "
                                f"{MAX_IMPLEMENTS_PER_NODE} ใบ (ชื่อกำกวม)")
                if capped:
                    session.run(
                        "MATCH (t:Ticket {id: $id}) "
                        "UNWIND $ids AS nid "
                        "MATCH (c:CodeNode {node_id: nid}) "
                        "MERGE (c)-[r:IMPLEMENTS]->(t) SET r.source = 'exact'",
                        id=issue_key, ids=capped)
                    logger.info(f"🎯 IMPLEMENTS backfill: {issue_key} ← {len(capped)} code nodes")
                return len(capped)
    except Exception as e:
        logger.warning(f"⚠️ IMPLEMENTS backfill skipped for {issue_key}: {e}")
        return 0

def get_neo4j_driver():
    """Helper function สำหรับสร้าง Connection ไปยัง Neo4j"""
    return GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    )

def project_prefix(scope: str) -> str | None:
    """รับได้ทั้งคีย์โปรเจกต์ ("DECO") และคีย์ตั๋ว/epic ("DECO-1") แล้วคืน prefix "DECO-"
    ผู้เรียกส่วนใหญ่ถือ epic_key อยู่แล้ว (นิสัยจาก SCRUM-42) จึงยอมรับทั้งสองแบบ"""
    if not scope or not scope.strip():
        return None
    return scope.strip().upper().split("-")[0] + "-"


# SCRUM-50: ความรู้ "โปรเจกต์นี้คืออะไร ทำไมไฟล์นี้มีอยู่" ไม่ได้อยู่ในตั๋ว แต่อยู่ในเอกสาร
# (.md → doc_section) และหัวไฟล์ (module) ซึ่ง ingester เก็บเป็น CodeNode ⇒ ไปนั่งอยู่ใน index
# ของโค้ด คนถามคำถามภาพรวมโดยสัญชาตญาณจะเรียก consult_knowledge_base แล้วไม่เจอ ทั้งที่คำตอบ
# อยู่ในกราฟแล้ว (เคส DecoLens 22 ส.ค.: PRODUCT.md ตอบข้อ "DecoLens คืออะไร" ได้เต็มใบ
# แต่ ask_guru มองไม่เห็นเพราะค้นแค่ chunk_embedding ซึ่งมีแต่ :Chunk ที่มาจากตั๋วล้วน)
def _code_ref(file_path: str, lineno=None, end_lineno=None) -> str:
    """SCRUM-51: reference ของโค้ด = path:บรรทัด — เปิด editor ตามไปดูได้ทันที
    node ที่ sync ก่อนมีเลขบรรทัด (จะได้ตอน re-sync) คืน path เฉยๆ ไม่ประกอบเลขมั่ว"""
    path = file_path or ""
    if lineno and end_lineno and end_lineno != lineno:
        return f"{path}:{lineno}-{end_lineno}"
    if lineno:
        return f"{path}:{lineno}"
    return path


# เอา doc_section อย่างเดียว ไม่เอา module: หัวไฟล์โค้ดเป็นความรู้ของ "ไฟล์นี้มีไว้ทำไม" ซึ่ง
# ตอบคำถามสายโค้ด ไม่ใช่สายธุรกิจ — วัดจริงแล้วมันไปเบียดตั๋วในคำถามกฎธุรกิจ (คำถาม
# "ร้านไม่ระบุราคา" เสียช่อง DECO-7 ให้หัวไฟล์ tag_materials_clip.py) ซึ่งคือการเอา noise
# ของโค้ดเข้ามาในเส้นความรู้ ตรงข้ามกับที่การ์ดต้องการ · หัวไฟล์ยังค้นได้ตามปกติที่
# consult_technical_architecture
DOC_NODE_TYPES = ["doc_section"]

# SCRUM-65: เอกสารบอกว่าระบบ *ควร* ทำงานยังไง ส่วนบั๊กคือช่องว่างระหว่าง "ควร" กับ "จริง"
# ซึ่งมีอยู่ในโค้ดฝั่งเดียว — คำถามที่ขึ้นต้นว่า "ทำไม...ถึงพัง" หรือ "แก้ตรงนี้ได้ไหม" จึงตอบ
# จากเอกสารไม่ได้เลย วัดจริง 25 ส.ค.: MVPitch ลงกราฟ 1,478 โหนด ในนั้นเป็นโค้ด 591 function
# 26 struct 209 constant 173 imports — ask_apollo มองไม่เห็นสักตัวเพราะกรองแต่ doc_section
# module ไม่อยู่ในชุดนี้ด้วยเหตุผลเดิมของ SCRUM-50: หัวไฟล์เคยเบียดตั๋วในคำถามกฎธุรกิจ
CODE_NODE_TYPES = ["function", "class", "method", "struct", "union", "enum", "interface",
                   "type", "constant", "config", "imports",
                   "table", "column", "policy", "rls", "trigger", "view"]


def search_doc_knowledge(question_embedding: list, top_k: int = 3,
                         project_key: str = None, node_types=None, label: str = "Document") -> list:
    """ค้นเอกสาร/หัวไฟล์ในกราฟ คืน list ของ (score, block) เพื่อให้ผู้เรียกรวมกับผลจากตั๋วได้

    ค้นระดับ CodeChunk เหมือนที่เส้นโค้ดทำ (ไม่ใช่ระดับ node) หัวข้อยาวๆ จะได้ถูกตัดเป็นท่อน
    แล้วแข่งด้วยท่อนที่ตรงคำถามจริง
    """
    node_types = node_types or DOC_NODE_TYPES
    prefix = project_prefix(project_key)
    candidates = top_k * 10 if prefix else top_k * 5
    candidates = min(candidates, 100)

    # dedup ราย node ก่อนคืนผล: หัวข้อเดียวถูก chunker ตัดเป็นหลาย chunk (เนื้อเต็ม + เศษหัวข้อ)
    # ถ้าคืนราย chunk เอกสารใบเดียวจะกินหลายช่องในผลค้นด้วยเนื้อซ้ำกัน — เจอจริงรอบแปดของ
    # DecoLens: "Capabilities and Constraints" โผล่สองแถว เหลือที่ให้ตั๋วช่องเดียว
    query = """
    CALL db.index.vector.queryNodes('code_chunk_embeddings', $candidates, $embedding)
    YIELD node AS chunk, score
    MATCH (doc:CodeNode)-[:HAS_CHUNK]->(chunk)
    WHERE doc.type IN $doc_types
    WITH doc, chunk, score ORDER BY score DESC
    WITH doc, collect({text: chunk.text, score: score})[0] AS best
    OPTIONAL MATCH (doc)-[:BELONGS_TO]->(e:Ticket)
    WITH doc, best, collect(e.id) AS epics
    WHERE $prefix IS NULL OR any(x IN epics WHERE x STARTS WITH $prefix)
    RETURN doc.name AS section, doc.file_path AS file_path, doc.ai_summary AS summary,
           doc.lineno AS lineno, doc.end_lineno AS end_lineno,
           best.text AS context, epics, best.score AS score
    ORDER BY score DESC
    LIMIT $top_k
    """

    out = []
    try:
        from core.config import settings
        from neo4j import GraphDatabase

        with GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)) as driver:
            with driver.session() as session:
                for record in session.run(query, candidates=candidates, top_k=top_k,
                                          embedding=question_embedding, prefix=prefix,
                                          doc_types=node_types):
                    path = record["file_path"] or ""
                    file_name = path.replace("\\", "/").split("/")[-1]
                    epics = [e for e in (record["epics"] or []) if e]
                    where = f" [Epic: {', '.join(epics)}]" if epics else ""
                    # เส้นเอกสารคงรูปแบบเดิมทุกตัวอักษร — เปลี่ยนโดยไม่จำเป็นคือทำให้ของที่
                    # อ่านผลอยู่แล้วพังฟรีๆ ส่วนเลนโค้ดใช้ไอคอน/ป้ายของตัวเองให้คนแยกออกว่ามาจากไหน
                    head = (f"📄 Document: {file_name} — หัวข้อ \"{record['section']}\""
                            if label == "Document" else
                            f"🧩 Code: {file_name} — {record['section']}")
                    block = (f"{head}{where}\n"
                             f"📌 Summary: {record['summary'] or 'None'}\n"
                             f"📖 Details: {record['context']}\n"
                             f"🔗 Reference: {_code_ref(path, record['lineno'], record['end_lineno']) or file_name}\n"
                             f"---")
                    out.append((record["score"], block))
    except Exception as e:
        import logging
        # fail-open: เส้นเอกสารเป็นของเสริม ห้ามทำให้คำตอบจากตั๋วหายไปด้วย
        logging.getLogger("Neo4jOps").error(f"❌ {label} Search Error (ignored): {e}")
    return out


def search_knowledge_graph(question_embedding: list, top_k: int = 3,
                           project_key: str = None, include_docs: bool = True,
                           question_text: str = "") -> str:
    """ค้นหาข้อมูลจาก Neo4j ด้วย Vector Search และดึง Graph Context กลับมา

    project_key (SCRUM-49): จำกัดผลไว้ในโปรเจกต์เดียว เช่น "DECO" หรือ "DECO-1"

    ทำไมกรองระดับ**โปรเจกต์** ไม่ใช่ระดับ epic ทั้งที่เส้นโค้ด (SCRUM-42) กรองด้วย epic:
    เส้นสายพ่อลูกของตั๋วไม่ครบ — วัดจากกราฟจริง 22 ส.ค. DECO 26 ใบเชื่อมถึง DECO-1 แค่ 25
    (DECO-26 หลุด ทั้งที่เป็นใบที่ตอบคำถามเรื่องเตียง/โซฟา), PLRS ขาด 9, SCRUM ขาด 21
    ⇒ กรองด้วย epic จะทิ้งเนื้อหาที่ถูกต้องแบบเงียบๆ ส่วน prefix ของ id ครบเสมอ
    """
    if not question_embedding:
        return "❌ Graph Search Error: query embedding is empty (embedding service unavailable?)"

    prefix = project_prefix(project_key)

    # ต้อง over-fetch ก่อนกรอง: ถ้าขอ index มาแค่ top_k แล้วค่อยตัดโปรเจกต์อื่นทิ้ง ผลจะเหลือน้อย
    # กว่าที่ขอ (หรือศูนย์) ทั้งที่ของถูกอยู่ลึกลงไป — ดึงเผื่อแล้ว LIMIT ทีหลัง
    # SCRUM-53: เมื่อ rerank ได้ (มี question_text) ดึงตั๋วมาเป็น pool กว้างกว่า top_k —
    # เคส margin ที่ตัวถูก "อยู่ใน candidates แต่แพ้อันดับ" จะได้มีตัวถูกให้ reranker กู้กลับ
    from core import reranker as _reranker
    want_rerank = bool(question_text) and _reranker.is_enabled()
    fetch_k = max(top_k * 4, 12) if want_rerank else top_k
    candidates = min(fetch_k * (10 if prefix else 3), 100)

    # คำสั่ง Cypher ผสมผสาน: หา Vector ที่ใกล้เคียง -> วิ่งไปหา Ticket -> วิ่งไปหา Component
    search_query = """
    CALL db.index.vector.queryNodes('chunk_embedding', $candidates, $embedding)
    YIELD node AS chunk, score
    MATCH (t:Ticket)-[:HAS_CHUNK]->(chunk)
    WHERE $prefix IS NULL OR t.id STARTS WITH $prefix
    OPTIONAL MATCH (t)-[:IMPACTS]->(c:Component)
    RETURN t.id AS ticket_id,
           t.summary AS summary,
           t.status AS status,
           collect(c.name) AS components,
           chunk.text AS context,
           score
    ORDER BY score DESC
    LIMIT $top_k
    """

    try:
        from core.config import settings
        from neo4j import GraphDatabase

        scored = []
        with GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)) as driver:
            with driver.session() as session:
                result = session.run(search_query, top_k=fetch_k, candidates=candidates,
                                     embedding=question_embedding, prefix=prefix)

                for record in result:
                    ticket_id = record["ticket_id"]
                    components = ", ".join(record["components"]) if record["components"] else "None"
                    # คัดมาเฉพาะข้อมูลเน้นๆ ให้ AI อ่าน
                    # 🔗 ทุกคำตอบต้องพาผู้ใช้ไปดูของจริงเองได้ ไม่ใช่ให้เชื่อคำสรุปอย่างเดียว
                    ref = f"{settings.JIRA_URL.rstrip('/')}/browse/{ticket_id}" if getattr(
                        settings, "JIRA_URL", "") else ticket_id
                    doc = (f"🎯 Ticket: {ticket_id} (Status: {record['status']})\n"
                           f"📌 Summary: {record['summary']}\n"
                           f"⚙️ Impacts Systems: {components}\n"
                           f"📖 Details: {record['context']}\n"
                           f"🔗 Reference: {ref}\n"
                           f"---")
                    scored.append((record["score"], doc))

        # SCRUM-50: เอกสารแข่งด้วยคะแนนกับตั๋วตรงๆ (bge-m3 สเกลเดียวกัน) — แต่มีเพดาน:
        # รอบแปดของ DecoLens เอกสารที่ match แบบผิวๆ ("Positioning" ติดเพราะวลี "ราคาที่ตรวจ
        # สอบทุกคืน") เบียดตั๋วที่ตอบตรงหลุดสองใบ ⇒ เส้นความรู้เป็นของตั๋วก่อน เอกสารเป็นตัวเสริม
        # กินได้อย่างมาก ~1/3 ของช่อง (top_k=3 → 1 ช่อง) ใบที่ดีที่สุดยังขึ้นได้เสมอ
        doc_cap = max(1, top_k // 3)
        doc_rows, code_rows = [], []
        if include_docs:
            doc_rows = sorted(search_doc_knowledge(question_embedding, top_k=top_k,
                                                   project_key=project_key),
                              key=lambda pair: pair[0], reverse=True)
            # SCRUM-65: เลนที่สาม — โหนดโค้ด เลนนี้มีเพดานของตัวเองแยกจากเอกสาร ไม่ใช่ยัดรวม
            # เข้า DOC_NODE_TYPES เพราะสัดส่วนที่ tune ไว้ระหว่างตั๋วกับเอกสาร (SCRUM-50) จะเพี้ยน
            code_rows = sorted(search_doc_knowledge(question_embedding, top_k=top_k,
                                                    project_key=project_key,
                                                    node_types=CODE_NODE_TYPES, label="Code"),
                               key=lambda pair: pair[0], reverse=True)

        # เพดานคุม "การเบียดตั๋ว" ไม่ใช่คุมจำนวนช่องทั้งหมด — ช่องที่ตั๋วเติมไม่เต็มต้องตกเป็น
        # ของเลนอื่น ไม่ใช่ปล่อยว่าง (MVPitch มีตั๋วใบเดียวแต่โค้ดพันกว่าโหนด)
        spare = max(0, top_k - len(scored))
        caps = {"doc": max(doc_cap, spare), "code": max(doc_cap, spare)}

        if want_rerank:
            # SCRUM-53: cross-encoder อ่านคู่ (คำถาม, เนื้อ) ตรงๆ แล้วจัดอันดับใหม่ทั้ง pool
            # เพดานยังคุมบน "ลำดับใหม่" (rerank แก้อันดับได้ แต่สัดส่วนช่องยังเป็นของตั๋วก่อน)
            # fail-open: rerank พัง = ลำดับ vector เดิม
            pool = ([("ticket", block) for _s, block in scored]
                    + [("doc", block) for _s, block in doc_rows]
                    + [("code", block) for _s, block in code_rows])
            ranked = _reranker.rerank(question_text,
                                      [((kind, block), block) for kind, block in pool])
            results_text, used = [], {"doc": 0, "code": 0}
            for (kind, block), _score in ranked:
                if kind in caps:
                    if used[kind] >= caps[kind]:
                        continue
                    used[kind] += 1
                results_text.append(block)
                if len(results_text) == top_k:
                    break
        else:
            scored.extend(doc_rows[:caps["doc"]])
            scored.extend(code_rows[:caps["code"]])
            scored.sort(key=lambda pair: pair[0], reverse=True)
            results_text = [block for _score, block in scored[:top_k]]

        if results_text:
            return "\n".join(results_text)
        scoped = f" ในโปรเจกต์ {prefix.rstrip('-')}" if prefix else ""
        return f"❌ No relevant context found in Graph{scoped}."

    except Exception as e:
        import logging
        logging.getLogger("Neo4jOps").error(f"❌ Graph Search Error: {e}")
        return f"❌ Graph Search Error: {e}"

def sync_unstructured_to_graph(issue_key: str, extracted_data: dict, embedding_vector: list = None,
                               raw_text: str = "", chunks: list = None):
    """นำข้อมูลที่ LLM สกัดได้ (Components) และ Vector Embeddings ไปผูกกับตั๋วใน Graph

    `chunks` is an optional list of (label, text) SECTIONS — see core.tools.chunking. When given,
    each section gets its own embedding and its own :Chunk node, and stale sections from a previous
    sync of the same ticket are removed. Everything used to be one chunk holding the entire raw
    text, which for a design contract averages a dozen unrelated topics into a single vector and
    retrieves nothing usefully. The old (embedding_vector, raw_text) pair still works unchanged, so
    callers that have not been migrated behave exactly as before.
    """
    section_rows = []
    if chunks:
        from core.llm_client import get_text_embedding
        for label, text in chunks:
            if not text or not str(text).strip():
                continue
            try:
                vector = get_text_embedding(text)
            except Exception as e:                      # noqa: BLE001 — one bad section must not
                logger.warning(f"embedding failed for {issue_key}::{label}: {e}")   # lose the rest
                continue
            if not vector:
                continue
            section_rows.append({"chunk_id": f"{issue_key}::{label}", "label": label,
                                 "text": text, "embedding": vector})

    def _create_unstructured_nodes(tx):
        # 1. วาดโหนด Component และลากเส้น IMPACTS
        components = extracted_data.get("components", [])
        for comp in components:
            if not comp: continue
            # แปลงชื่อระบบให้เป็นตัวใหญ่ทั้งหมดเพื่อลดความซ้ำซ้อน (เช่น payment api -> PAYMENT API)
            comp_name = str(comp).strip().upper()

            query_comp = """
            MATCH (t:Ticket {id: $id})
            MERGE (c:Component {name: $comp_name})
            MERGE (t)-[:IMPACTS]->(c)
            """
            tx.run(query_comp, id=issue_key, comp_name=comp_name)

        # 2a. SECTION CHUNKS — one :Chunk per section, each with its own embedding.
        if section_rows:
            tx.run("""
                MATCH (t:Ticket {id: $id})
                UNWIND $rows AS row
                MERGE (ch:Chunk {chunk_id: row.chunk_id})
                SET ch.text = row.text,
                    ch.embedding = row.embedding,
                    ch.label = row.label
                MERGE (t)-[:HAS_CHUNK]->(ch)
            """, id=issue_key, rows=section_rows)
            # Drop sections this ticket no longer has (a contract that lost its schema_changes
            # must not keep answering queries from the previous version).
            tx.run("""
                MATCH (t:Ticket {id: $id})-[:HAS_CHUNK]->(ch:Chunk)
                WHERE ch.chunk_id STARTS WITH $prefix AND NOT ch.chunk_id IN $keep
                DETACH DELETE ch
            """, id=issue_key, prefix=f"{issue_key}::",
                 keep=[r["chunk_id"] for r in section_rows])

        # 2. เก็บ Chunk และ Vector Embedding ลง Graph (แทนที่ ChromaDB)
        if embedding_vector and raw_text and not section_rows:
            # สร้าง ID เฉพาะให้ Chunk ของตั๋วใบนี้
            chunk_id = f"{issue_key}_chunk_1"

            query_chunk = """
            MATCH (t:Ticket {id: $id})
            MERGE (ch:Chunk {chunk_id: $chunk_id})
            SET ch.text = $raw_text,
                ch.embedding = $embedding
            MERGE (t)-[:HAS_CHUNK]->(ch)
            """
            tx.run(query_chunk,
                   id=issue_key,
                   chunk_id=chunk_id,
                   raw_text=raw_text,
                   embedding=embedding_vector)

    try:
        from core.config import settings
        with GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)) as driver:
            with driver.session() as session:
                session.execute_write(_create_unstructured_nodes)
        return True
    except Exception as e:
        logger.error(f"❌ Neo4j Unstructured Sync Error: {e}")
        return False

def _create_graph_nodes(tx, ticket_data):
    """รันคำสั่ง Cypher เพื่ออัปเดตข้อมูล Ticket และความสัมพันธ์ลง Graph"""

    # 1. สร้าง Node: Ticket (สร้างใหม่หรืออัปเดตของเดิม)
    query_ticket = """
    MERGE (t:Ticket {id: $id})
    SET t.summary = $summary, 
        t.status = $status, 
        t.type = $type
    """
    tx.run(query_ticket,
           id=ticket_data['issue_key'],
           summary=ticket_data.get('summary', ''),
           status=ticket_data.get('status', ''),
           type=ticket_data.get('issue_type', ''))

    # 🧹 [เพิ่มใหม่] กวาดล้างเส้นความสัมพันธ์เก่าระหว่างตั๋วทิ้งก่อน (ป้องกัน Ghost Links)
    # ลบเฉพาะเส้นที่ชี้จากตั๋วใบนี้ ไปหา "ตั๋วใบอื่น" เท่านั้น (ไม่กระทบ User หรือ Data อื่น)
    query_clear_edges = """
    MATCH (t:Ticket {id: $id})-[r]->(other:Ticket)
    DELETE r
    """
    tx.run(query_clear_edges, id=ticket_data['issue_key'])

    # 2. สร้างเส้นความสัมพันธ์: Parent (ถ้ามี)
    if ticket_data.get('parent_key'):
        query_parent = """
        MATCH (child:Ticket {id: $id})
        MERGE (parent:Ticket {id: $parent_id})
        MERGE (child)-[:HAS_PARENT]->(parent)
        """
        tx.run(query_parent, id=ticket_data['issue_key'], parent_id=ticket_data['parent_key'])

    # 3. สร้างเส้นความสัมพันธ์: Issue Links (Blocks, Relates to, ฯลฯ)
    # ข้อมูลจาก jira_ops จะมาเป็น list of dicts เช่น [{'type':'blocks','target':'SCRUM-31','direction':'outward'}]
    #
    # 1 link = 1 outward edge: ลิงก์ Jira 1 เส้นปรากฏ  2 มุมมอง (outward "blocks" / inward "is blocked
    # by") บนตั๋วคนละใบ. เขียนเฉพาะ "outward" → ได้ edge เดียวต่อลิงก์ ทิศ blocker→blocked ใช้ชื่อ type
    # ตาม Jira (BLOCKS/RELATES_TO). "is blocked by" หาได้จากการเดิน edge ย้อนกลับ ไม่ต้องมี edge ซ้ำ.
    for link in ticket_data.get('issue_links', []):
        if link.get('direction') == 'inward':
            continue  # inward = มุมมองย้อนของ outward บนตั๋วอีกใบ — ข้าม กัน edge ซ้ำ/กลับด้าน
        # แปลงชื่อความสัมพันธ์ให้อยู่ในรูปแบบตัวพิมพ์ใหญ่คั่นด้วย _ (เช่น "blocks" -> "BLOCKS")
        rel_type = str(link['type']).upper().replace(" ", "_").replace("-", "_")
        target_id = link['target']

        query_link = f"""
        MATCH (t1:Ticket {{id: $id}})
        MERGE (t2:Ticket {{id: $target_id}})
        MERGE (t1)-[:{rel_type}]->(t2)
        """
        tx.run(query_link, id=ticket_data['issue_key'], target_id=target_id)

def sync_ticket_to_graph(ticket_data: dict) -> bool:
    """ฟังก์ชันรับข้อมูลจาก Jira มารันลง Neo4j"""
    if not ticket_data or not ticket_data.get("success"):
        return False

    try:
        with GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)) as driver:
            with driver.session() as session:
                # one node per ticket: keep :Ticket(id) unique so requirements, tests, and code
                # all attach to the SAME node (prevents the :Ticket vs :JiraTicket split from
                # ever recurring). Schema stmt runs in its own tx, before the data write.
                session.run("CREATE CONSTRAINT ticket_id_unique IF NOT EXISTS "
                            "FOR (t:Ticket) REQUIRE t.id IS UNIQUE")
                session.execute_write(_create_graph_nodes, ticket_data)
        return True
    except Exception as e:
        logger.error(f"❌ Neo4j Ingestion Error: {e}")
        return False

def search_code_graph(question_embedding: list, question_text: str = "", top_k: int = 5,
                      epic_key: str = None) -> str:
    """ค้นหาข้อมูลโครงสร้างโค้ดแบบ Hybrid (List Concatenation)

    epic_key (optional, SCRUM-42): จำกัดผลให้อยู่ใต้ epic เดียว — พอกราฟถือหลายโปรเจกต์
    (PLRS + DECO) การค้นแบบไม่ scope จะลากโค้ดข้ามโปรเจกต์มาปนกัน
    """
    if not question_embedding:
        return "❌ Code Graph Search Error: query embedding is empty (embedding service unavailable?)"

    # SCRUM-53: ดึง pool กว้างกว่า top_k เมื่อ rerank ได้ — เคส RIDER_CONTAIN (G3): ตัวถูก
    # อยู่ใน candidates แต่แพ้เพื่อนบ้านชื่อคล้ายด้วย margin บาง cross-encoder กู้อันดับกลับได้
    # เฉพาะเมื่อตัวถูกยังอยู่ใน pool ที่มันเห็น
    from core import reranker as _reranker
    want_rerank = bool(question_text) and _reranker.is_enabled()
    fetch_k = max(top_k * 4, 12) if want_rerank else top_k

    search_query = """
    // 1. ตะกร้า Vector (หาความหมาย)
    CALL db.index.vector.queryNodes('code_chunk_embeddings', $top_k, $embedding)
    YIELD node AS chunk_vec, score AS vec_score
    MATCH (c_vec:CodeNode)-[:HAS_CHUNK]->(chunk_vec)
    WITH collect({c: c_vec, chunk: chunk_vec, score: vec_score}) AS vec_results

    // 2. ตะกร้า Keyword (หาชื่อฟังก์ชันตรงๆ)
    OPTIONAL MATCH (c_kw:CodeNode)-[:HAS_CHUNK]->(chunk_kw:CodeChunk)
    WHERE $question_text <> "" AND size(c_kw.name) > 3 AND toLower($question_text) CONTAINS toLower(c_kw.name)
    WITH vec_results, collect({c: c_kw, chunk: chunk_kw, score: 1.0}) AS kw_results

    // 🌟 3. ตะกร้า Two-Hop (Cross-domain: หาตั๋ว Jira แล้วดึงโค้ดที่เกี่ยวข้องมาโชว์) 🌟
    OPTIONAL MATCH (t:Ticket)<-[:IMPLEMENTS|BELONGS_TO]-(c_tkt:CodeNode)-[:HAS_CHUNK]->(chunk_tkt:CodeChunk)
    WHERE $question_text <> "" AND toUpper($question_text) CONTAINS toUpper(t.id)
    WITH vec_results, kw_results, collect({c: c_tkt, chunk: chunk_tkt, score: 1.0}) AS tkt_results

    // เทรวมทั้ง 3 ตะกร้าเข้าด้วยกัน
    UNWIND (vec_results + kw_results + tkt_results) AS res
    WITH res.c AS c, res.chunk AS chunk, res.score AS score
    WHERE c IS NOT NULL
      AND ($epic_key IS NULL OR (c)-[:BELONGS_TO]->(:Ticket {id: $epic_key}))
    WITH c, chunk, max(score) AS final_score
    ORDER BY final_score DESC
    LIMIT $top_k

    // ดึง Impact (หน้า-หลัง-ตั๋ว)
    OPTIONAL MATCH (c)-[:CALLS]->(callee:CodeNode)
    OPTIONAL MATCH (caller:CodeNode)-[:CALLS]->(c)
    OPTIONAL MATCH (c)-[ri:IMPLEMENTS]->(t:Ticket)
    OPTIONAL MATCH (c)-[:BELONGS_TO]->(e:Ticket)

    RETURN c.name AS function_name,
           c.file_path AS file_path,
           c.ai_summary AS summary,
           c.lineno AS lineno,
           c.end_lineno AS end_lineno,
           chunk.text AS code_content,
           e.id AS epic_ticket,
           collect(DISTINCT callee.name) AS calls_to,
           collect(DISTINCT caller.name) AS called_by,
           collect(DISTINCT {id: t.id, src: coalesce(ri.source, 'semantic')}) AS implemented_tickets,
           final_score AS score
    """

    try:
        from core.config import settings
        from neo4j import GraphDatabase

        results_text = []
        with GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)) as driver:
            with driver.session() as session:
                result = session.run(search_query, top_k=fetch_k, embedding=question_embedding,
                                     question_text=question_text,
                                     epic_key=(epic_key or "").strip().upper() or None)

                for record in result:
                    deps_to = ", ".join(record["calls_to"]) if record["calls_to"] else "None"
                    deps_from = ", ".join(record["called_by"]) if record["called_by"] else "None"
                    tickets = format_links(record["implemented_tickets"])

                    doc = (f"🛠️ Code: {record['function_name']} (in {record['file_path']})\n"
                           f"📖 Summary: {record['summary']}\n"
                           f"👇 [Downstream] It calls: {deps_to}\n"
                           f"👆 [Upstream Impact] Called by: {deps_from}\n"
                           f"💼 [Business Impact] Related Tickets: {tickets} (Epic: {record['epic_ticket']})\n"
                           f"💻 Raw Code:\n{record['code_content']}\n"
                           f"🔗 Reference: {_code_ref(record['file_path'], record['lineno'], record['end_lineno'])}\n"
                           f"---")
                    results_text.append(doc)

        if want_rerank and len(results_text) > top_k:
            ranked = _reranker.rerank(question_text, [(b, b) for b in results_text], top_k=top_k)
            results_text = [b for b, _s in ranked]
        else:
            results_text = results_text[:top_k]

        return "\n".join(results_text) if results_text else NO_CODE_RESULTS

    except Exception as e:
        import logging
        # 🌟 นี่คือ Error แท้จริงที่เราจะได้เห็นถ้ามีอะไรพัง!
        logging.getLogger("Neo4jOps").error(f"❌ Code Graph Search Error: {e}")
        return f"❌ Code Graph Search Error: {e}"

def search_test_cases_by_vector(query_text: str, top_k: int = 5, issue_key: str = None) -> str:
    """
    ค้นหา Test Case และ Test Script ใน Graph ด้วย AI Vector Semantic Search
    issue_key (optional): จำกัดผลเฉพาะ TC ที่ VALIDATES ticket นั้น — กัน match ข้ามโปรเจกต์
    """
    try:
        query_embedding = get_text_embedding(query_text)
        if not query_embedding:
            return json.dumps({"status": "Error",
                               "message": "Query embedding is empty (embedding service unavailable?)"})

        # size() guard: ข้าม embedding ที่ว่างหรือมิติไม่ตรง (ข้อมูลเสียจาก sync เก่า) แทนที่จะพังทั้ง query
        ticket_filter = ""
        if issue_key:
            ticket_filter = "AND (tc)-[:VALIDATES]->(:Ticket {id: $issue_key})"

        search_query = f"""
        MATCH (tc:TestCase)
        WHERE tc.embedding IS NOT NULL AND size(tc.embedding) = size($query_embedding)
        {ticket_filter}
        WITH tc, vector.similarity.cosine(tc.embedding, $query_embedding) AS score
        WHERE score > 0.60

        OPTIONAL MATCH (ts:TestScript)-[:IMPLEMENTS]->(tc)

        OPTIONAL MATCH (tc)-[:VALIDATES]->(vt:Ticket)

        RETURN
            tc.tc_id AS tc_id,
            tc.tc_uid AS tc_uid,
            tc.title AS title,
            tc.is_automated AS is_automated,
            tc.source_csv AS source_csv,
            tc.robot_file AS robot_file,
            tc.robot_lineno AS robot_lineno,
            collect(DISTINCT vt.id) AS tickets,
            ts.name AS robot_script,
            score
        ORDER BY score DESC
        LIMIT $top_k
        """

        driver = get_neo4j_driver()  # สมมติว่าใน neo4j_ops.py มีฟังก์ชันนี้อยู่แล้ว
        results = []
        with driver.session() as session:
            records = session.run(search_query, query_embedding=query_embedding, top_k=top_k,
                                  issue_key=issue_key)
            for record in records:
                # SCRUM-51: reference สามชั้นของเทสเคส — ตั๋วที่มันคุม (Jira), CSV ที่ Athena
                # ออกแบบ (ที่มา), และไฟล์ .robot:บรรทัด (ตัวสคริปต์ที่รันจริง)
                refs = {}
                tickets = [t for t in (record["tickets"] or []) if t]
                if tickets and getattr(settings, "JIRA_URL", ""):
                    refs["jira"] = [f"{settings.JIRA_URL.rstrip('/')}/browse/{t}" for t in tickets]
                if record["source_csv"]:
                    refs["design_csv"] = record["source_csv"]
                if record["robot_file"]:
                    refs["robot"] = (f"{record['robot_file']}:{record['robot_lineno']}"
                                     if record["robot_lineno"] else record["robot_file"])
                results.append({
                    "TestCase_ID": record["tc_id"],
                    "TC_UID": record["tc_uid"],
                    "Title": record["title"],
                    "Automated": record["is_automated"],
                    "Robot_Script": record["robot_script"] if record["robot_script"] else "None",
                    "Match_Score": round(record["score"], 3),
                    "References": refs or None,
                })

        if not results:
            return json.dumps({"status": "Success", "message": "No relevant test cases found.", "data": []})

        return json.dumps({"status": "Success", "data": results})

    except Exception as e:
        return json.dumps({"status": "Error", "message": str(e)})

def trace_code_impact(target: str, top_k: int = 5, epic_key: str = None) -> str:
    """
    Impact Analysis แบบ deterministic: ไล่เส้นความสัมพันธ์ใน Graph ตรงๆ
    (CALLS ขาเข้า/ขาออก, IMPLEMENTS ticket, VALIDATES test case)
    ไม่พึ่ง vector similarity — แม่นกว่าสำหรับคำถาม "แก้ X แล้วกระทบอะไร"

    target: ชื่อ function/class/keyword หรือ Jira ticket key (เช่น SCRUM-30)
    epic_key (optional, SCRUM-42): จำกัด seed ให้อยู่ใต้ epic เดียว — ชื่อ generic อย่าง
    "check" เจอได้ทุกโปรเจกต์ในกราฟ ถ้าไม่ scope
    """
    import re as _re

    ticket_match = _re.fullmatch(TICKET_KEY, target.strip().upper())
    epic_filter = "($epic_key IS NULL OR (seed)-[:BELONGS_TO]->(:Ticket {id: $epic_key}))"
    epic_param = (epic_key or "").strip().upper() or None

    if ticket_match:
        # evidence first (13 Nov 2026): code the card names or its commits wrote, then the AI's guesses
        seed_clauses = [("MATCH (seed:CodeNode)-[sr:IMPLEMENTS]->(:Ticket {id: $target}) "
                         f"WHERE {epic_filter} "
                         "WITH seed, min(CASE coalesce(sr.source, 'semantic') WHEN 'exact' THEN 0 "
                         "WHEN 'commit' THEN 1 ELSE 2 END) AS rank ORDER BY rank")]
        params = {"target": target.strip().upper(), "top_k": top_k, "epic_key": epic_param}
    else:
        # SCRUM-45: exact ก่อน — 'match' เคยเด้งไป material_of, 'setUp' เด้งไป
        # git_setup_workspace ของโปรเจกต์อื่น ทั้งที่มี node ชื่อตรงเป๊ะอยู่; CONTAINS
        # เป็น fallback เมื่อ exact ไม่เจออะไรเลย
        seed_clauses = [
            f"""
        MATCH (seed:CodeNode)
        WHERE toLower(seed.name) = toLower($target)
          AND {epic_filter}
        """,
            f"""
        MATCH (seed:CodeNode)
        WHERE (toLower(seed.name) CONTAINS toLower($target)
           OR toLower(coalesce(seed.ai_summary, '')) CONTAINS toLower($target))
          AND {epic_filter}
        """,
        ]
        params = {"target": target.strip(), "top_k": top_k, "epic_key": epic_param}

    trace_body = """
    WITH DISTINCT seed LIMIT $top_k
    OPTIONAL MATCH (caller:CodeNode)-[:CALLS]->(seed)
    OPTIONAL MATCH (up2:CodeNode)-[:CALLS]->(caller)
    OPTIONAL MATCH (seed)-[:CALLS]->(callee:CodeNode)
    OPTIONAL MATCH (seed)-[ri:IMPLEMENTS]->(t:Ticket)
    OPTIONAL MATCH (tc:TestCase)-[:VALIDATES]->(t)
    OPTIONAL MATCH (tv:CodeNode)-[:VALIDATES]->(seed)
    OPTIONAL MATCH (seed)-[:BELONGS_TO]->(ep:Ticket)
    RETURN seed.name AS name,
           seed.type AS type,
           seed.file_path AS file_path,
           seed.lineno AS lineno,
           seed.end_lineno AS end_lineno,
           ep.id AS epic,
           left(coalesce(seed.ai_summary, ''), 150) AS summary,
           collect(DISTINCT caller.name + '  [' + caller.file_path + ']') AS called_by,
           collect(DISTINCT up2.name) AS upstream_2hop,
           collect(DISTINCT callee.name) AS calls_to,
           collect(DISTINCT {id: t.id, src: coalesce(ri.source, 'semantic')}) AS tickets,
           collect(DISTINCT tc.tc_id + ': ' + coalesce(tc.title, '')) AS test_cases,
           collect(DISTINCT tv.name) AS validated_by_code
    """

    try:
        results_text = []
        driver = get_neo4j_driver()
        with driver.session() as session:
            records = []
            for clause in seed_clauses:
                records = list(session.run(clause + trace_body, **params))
                if records:
                    break  # exact เจอแล้ว ไม่ต้องถอยไป CONTAINS
            for rec in records:
                # 🧪 รวมเทสสองชนิด: TestCase ของ Athena (ผ่าน ticket) + test function ในโค้ด
                # ที่ VALIDATES ตรงเข้า node (SCRUM-43a — DecoLens ไม่มี Athena TestCase
                # แต่มีเทสจริงในรีโป การโชว์แค่ชนิดแรกทำให้ช่องนี้ดูว่างทั้งที่เทสมี)
                guards = [g for g in rec['test_cases'] if g]
                guards += [f"{name}()" for name in rec['validated_by_code'] if name]
                # ติดป้าย epic ทุกแถว (SCRUM-42) — ตอนไม่ scope จะได้เห็นทันทีว่าแถวไหนมาจากไหน
                doc = (f"🎯 Impact Node: {rec['name']} ({rec['type']}) — {rec['file_path']}"
                       f"  [Epic: {rec['epic'] or 'ไม่ผูก epic'}]\n"
                       f"📖 {rec['summary']}\n"
                       f"👆 Called by (จุดที่พังถ้าแก้): {', '.join(rec['called_by']) or 'None'}\n"
                       f"👆👆 Upstream 2-hop: {', '.join(rec['upstream_2hop']) or 'None'}\n"
                       f"👇 It calls: {', '.join(rec['calls_to']) or 'None'}\n"
                       f"💼 Implements Tickets: {format_links(rec['tickets'])}\n"
                       f"🧪 Tests guarding: {', '.join(guards) or 'None'}\n"
                       f"🔗 Reference: {_code_ref(rec['file_path'], rec['lineno'], rec['end_lineno'])}\n"
                       f"---")
                results_text.append(doc)
        driver.close()

        if not results_text:
            scope_note = f" (scoped to epic {epic_param})" if epic_param else ""
            return (f"❌ No CodeNode found for '{target}'{scope_note}. "
                    f"Try a different keyword, or sync the codebase first if this code is new.")
        return f"🕸️ Dependency Trace for '{target}':\n" + "\n".join(results_text)

    except Exception as e:
        logger.error(f"❌ Impact Trace Error: {e}")
        return f"❌ Impact Trace Error: {e}"


def get_test_results(issue_key: str, limit: int = 3) -> str:
    """
    ดึงผลรัน test ล่าสุดของ Jira Ticket จาก graph (TestRun -[:EXECUTED]-> TestCase)
    ข้อมูลมาจาก Jenkins/Robot ผ่าน tools/sync_test_results.py (push model)
    limit: จำนวนรอบรันล่าสุดที่ต้องการ (default 3 — พอเห็น trend)
    """
    query = """
    MATCH (run:TestRun)-[e:EXECUTED]->(tc:TestCase)-[:VALIDATES]->(:Ticket {id: $issue_key})
    WITH run, collect({tc_id: tc.tc_id, title: tc.title, status: e.status,
                       duration_s: e.duration_s, error: e.error_message,
                       robot_ref: CASE WHEN e.robot_file IS NULL THEN NULL
                                       WHEN e.robot_lineno IS NULL THEN e.robot_file
                                       ELSE e.robot_file + ':' + toString(e.robot_lineno) END
                       }) AS results
    ORDER BY run.started_at DESC
    LIMIT $limit
    RETURN run.run_id AS run_id, run.source AS source, run.build_number AS build,
           run.started_at AS started_at, run.log_url AS log_url,
           run.passed AS run_passed, run.failed AS run_failed,
           run.infra_failure AS infra_failure, results
    """
    try:
        driver = get_neo4j_driver()
        runs = []
        with driver.session() as session:
            for rec in session.run(query, issue_key=issue_key, limit=limit):
                ticket_results = rec["results"]
                passed = sum(1 for r in ticket_results if r["status"] == "PASS")
                row = {
                    "run_id": rec["run_id"],
                    "source": rec["source"],
                    "build": rec["build"],
                    "started_at": rec["started_at"],
                    "log_url": rec["log_url"],
                    "ticket_passed": f"{passed}/{len(ticket_results)}",
                    "results": [
                        {k: v for k, v in r.items() if v is not None}
                        for r in sorted(ticket_results, key=lambda x: x["tc_id"] or "")
                    ],
                }
                # SCRUM-57: รอบที่ล่มเพราะ infra ไม่ใช่ verdict — ติดป้ายกันคนอ่าน (คนหรือ agent)
                # เอา 0/31 ของ env พังไปสรุปว่าเทสตก (jenkins-19)
                if rec["infra_failure"]:
                    row["infra_failure"] = True
                    row["note"] = ("INFRA FAILURE — environment died before the tests ran; "
                                   "this run is history, NOT a verdict on the code")
                runs.append(row)
        driver.close()

        if not runs:
            return json.dumps({"status": "Not Found",
                               "message": f"No test execution results recorded for {issue_key} yet. "
                                          f"Run the Jenkins regression job first."})
        payload = {"status": "Success", "issue": issue_key, "runs": runs}
        latest_real = next((r for r in runs if not r.get("infra_failure")), None)
        if runs[0].get("infra_failure"):
            payload["latest_verdict"] = (
                f"run {latest_real['run_id']}: {latest_real['ticket_passed']} passed "
                f"(the newer {runs[0]['run_id']} was an infra failure, not a verdict)"
                if latest_real else
                f"NONE — every recent run was an infra failure (fix the environment first)")
        return json.dumps(payload, default=str)
    except Exception as e:
        return json.dumps({"status": "Error", "message": str(e)})


def get_ticket_automation_coverage(issue_key: str) -> str:
    """
    ตรวจสอบเปอร์เซ็นต์ Automation Coverage ของ Jira Ticket
    """
    query = """
    MATCH (tc:TestCase)-[:VALIDATES]->(t:Ticket {id: $issue_key})
    WITH count(tc) AS total_cases,
         sum(CASE WHEN tc.is_automated = true THEN 1 ELSE 0 END) AS automated_cases
    RETURN 
        total_cases, 
        automated_cases,
        (CASE WHEN total_cases = 0 THEN 0 ELSE (toFloat(automated_cases) / total_cases) * 100 END) AS coverage_percent
    """

    try:
        driver = get_neo4j_driver()
        with driver.session() as session:
            record = session.run(query, issue_key=issue_key).single()

        if not record or record["total_cases"] == 0:
            return json.dumps({"status": "Not Found", "message": f"No test cases designed for {issue_key} yet."})

        return json.dumps({
            "Issue": issue_key,
            "Total_TestCases": record["total_cases"],
            "Automated_Scripts": record["automated_cases"],
            "Coverage_Percentage": f"{round(record['coverage_percent'], 2)}%"
        })
    except Exception as e:
        return json.dumps({"status": "Error", "message": str(e)})