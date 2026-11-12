"""No-LLM checks for SCRUM-43(a)+(b): VALIDATES from test callers, exact-match IMPLEMENTS.

Born from the DecoLens onboarding (2026-08-18): the graph had zero VALIDATES edges because test
functions were recorded as plain CALLS, and IMPLEMENTS was missed even when the ticket text named
the function verbatim — the link depended on semantic similarity getting lucky.

Two tiers:
  1. Pure checks (always run): _is_test_caller, the visitor's parent_class tracking, and
     match_code_identifiers' word-boundary rules.
  2. Graph checks (need the local Neo4j from docker-compose.knowledge.yml): edge creation via
     ingest_code_to_graph, run_exact_match_pass, and backfill_implements_from_text, on throwaway
     ZZEVAL-* nodes that are cleaned up afterwards. Skipped with a warning if Neo4j is down —
     skipping is reported, never disguised as a pass.

    python evals/test_graph_edges.py
"""
import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.tools.neo4j_ops import match_code_identifiers  # noqa: E402
from tools.sync_code_pipeline import (  # noqa: E402
    PythonCodeVisitor,
    _is_test_caller,
    ingest_code_to_graph,
    run_exact_match_pass,
)

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# ── Tier 1: pure checks ──────────────────────────────────────────────────────
print("== _is_test_caller ==")
check("test_ function is a test caller",
      _is_test_caller({"type": "function", "name": "test_booking", "parent_class": ""}))
check("method of Test class is a test caller (unittest style, no test_ prefix)",
      _is_test_caller({"type": "function", "name": "helper_assert", "parent_class": "TestBooking"}))
check("Test class node itself is a test caller",
      _is_test_caller({"type": "class", "name": "TestBooking", "parent_class": ""}))
check("plain function is not a test caller",
      not _is_test_caller({"type": "function", "name": "check_booking", "parent_class": ""}))
check("class named Booking is not a test caller",
      not _is_test_caller({"type": "class", "name": "Booking", "parent_class": ""}))

print("== visitor parent_class tracking ==")
SRC = '''
class TestRoom:
    def check_area(self):
        drop_riders()

def test_alone():
    guess_room()

def plain():
    pass
'''
visitor = PythonCodeVisitor("fake_eval_module.py", SRC, "ZZEVAL-1")
visitor.visit(ast.parse(SRC))
by_name = {d["name"]: d for d in visitor.extracted_data}
check("method inside class records its parent_class",
      by_name["check_area"]["parent_class"] == "TestRoom")
check("top-level function records empty parent_class",
      by_name["test_alone"]["parent_class"] == "")
check("class stack unwinds (function after class is not inside it)",
      by_name["plain"]["parent_class"] == "")

print("== match_code_identifiers ==")
NODES = [
    {"node_id": "f::guess_room", "name": "guess_room", "file_path": "/x/match.py"},
    {"node_id": "f::go", "name": "go", "file_path": "/x/webapp/js/go.js"},
    {"node_id": "f::renderShare", "name": "renderShare", "file_path": "/x/webapp/js/08-owner-init.js"},
]
check("verbatim name matches",
      "f::guess_room" in match_code_identifiers("ปรับ guess_room ให้กันห้องซ้ำ", NODES))
check("name does not match inside a longer identifier",
      "f::guess_room" not in match_code_identifiers("เพิ่ม guess_room_size ใหม่", NODES))
check("attribute reference still matches (dot is a boundary)",
      "f::guess_room" in match_code_identifiers("เรียก matcher.guess_room() ตรงนี้", NODES))
check("short name (go) never matches as an identifier",
      "f::go" not in match_code_identifiers("let's go with this plan", NODES))
check("file path mention links NOTHING (SCRUM-45: a path names a file, not a function)",
      match_code_identifiers("โค้ดที่รับผิดชอบ: webapp/js/go.js และ /x/match.py:366", NODES) == [])
check("camelCase name matches",
      "f::renderShare" in match_code_identifiers("ปุ่มแชร์มาจาก renderShare", NODES))
check("empty text matches nothing", match_code_identifiers("", NODES) == [])

# 12 Nov 2026: Olympus's code→OLY links were ~1 in 3 right — generic names linked everywhere
MANY = NODES + [{"node_id": f"f{i}::main", "name": "main", "file_path": f"/x/tool{i}.py"} for i in range(5)] \
    + [{"node_id": "f::Done", "name": "Done", "file_path": "/x/loop_graph.py"},
       {"node_id": "f::lookback_for", "name": "lookback_for", "file_path": "/x/run_kb_sync.py"}]
check("a name five files define points at none of them (`main`)",
      not any(i.endswith("::main") for i in match_code_identifiers("แก้ `main` ให้ exit code ถูก", MANY)))
check("a plain word in prose links nothing (status 'Done')",
      "f::Done" not in match_code_identifiers("การ์ดนี้ Done แล้ว ปิดได้", MANY))
check("…but the same word written as code does",
      "f::Done" in match_code_identifiers("loop จบด้วย `Done` เมื่อได้คำตอบ", MANY)
      and "f::Done" in match_code_identifiers("raise Done(result)", MANY))
check("a specific identifier still matches in prose", "f::lookback_for" in match_code_identifiers(
    "catch-up ใช้ lookback_for ย้อนถึงรอบที่สำเร็จ", MANY))

# ── Tier 2: graph checks (local Neo4j) ───────────────────────────────────────
print("== graph edges (Neo4j) ==")
from neo4j import GraphDatabase  # noqa: E402
from core.config import settings  # noqa: E402

EPIC, TICKET, TICKET2 = "ZZEVAL-1", "ZZEVAL-2", "ZZEVAL-3"
FILE = "/zzeval/fake_eval_module.py"


def cleanup(session):
    session.run("MATCH (c:CodeNode) WHERE c.node_id STARTS WITH $p DETACH DELETE c", p="/zzeval/")
    session.run("MATCH (t:Ticket) WHERE t.id STARTS WITH 'ZZEVAL-' DETACH DELETE t")


try:
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    with driver.session() as session:
        session.run("RETURN 1")
except Exception as e:
    print(f"  SKIP Neo4j unreachable ({e}) — graph-tier checks NOT run")
    driver = None

if driver:
    # ai_summary/code_snippet ว่างโดยตั้งใจ — ingest จะไม่เรียก embedding เลย eval ไม่ต้องพึ่ง Ollama
    def node(name, calls, ntype="function", parent_class=""):
        return {"type": ntype, "name": name, "file_path": FILE, "epic_key": EPIC,
                "parent_class": parent_class, "docstring": "", "code_snippet": "",
                "ai_summary": "", "calls": calls}

    NODES_DATA = [
        node("check_booking", []),
        node("test_check_booking", ["check_booking"]),
        node("helper_assert", ["check_booking"], parent_class="TestBooking"),
        node("plain_caller", ["check_booking"]),
    ]
    with driver.session() as session:
        cleanup(session)
        ingest_code_to_graph(NODES_DATA)

        rows = session.run("""
            MATCH (a:CodeNode)-[r]->(b:CodeNode {name: 'check_booking'})
            WHERE a.node_id STARTS WITH '/zzeval/'
            RETURN a.name AS caller, type(r) AS rel
            """)
        edges = {(r["caller"], r["rel"]) for r in rows}
        check("test_ caller gets CALLS and VALIDATES",
              {("test_check_booking", "CALLS"), ("test_check_booking", "VALIDATES")} <= edges)
        check("Test-class method gets VALIDATES",
              ("helper_assert", "VALIDATES") in edges)
        check("plain caller gets CALLS only",
              ("plain_caller", "CALLS") in edges and ("plain_caller", "VALIDATES") not in edges)

        # SCRUM-41: epic ยังไม่มีตั๋วลูก ณ จุดนี้ — ต้องเตือน ไม่ใช่เงียบ
        from tools.sync_code_pipeline import epic_children_warning
        check("epic with no child tickets warns about sync order",
              "ยังไม่มีตั๋วลูก" in epic_children_warning(EPIC))

        # exact-match: ตั๋วลูกของ epic เอ่ยชื่อ check_booking ตรงๆ
        session.run("""
            MERGE (t:Ticket {id: $t}) SET t.summary = 'แก้ check_booking ให้กันจองซ้ำ'
            WITH t MATCH (e:Ticket {id: $e}) MERGE (t)-[:HAS_PARENT]->(e)
            """, t=TICKET, e=EPIC)
        check("epic with a child ticket warns nothing",
              epic_children_warning(EPIC) == "")
        linked = run_exact_match_pass(session, EPIC)
        got = session.run("""
            MATCH (c:CodeNode {name: 'check_booking'})-[:IMPLEMENTS]->(t:Ticket {id: $t})
            RETURN count(*) AS n""", t=TICKET).single()["n"]
        check("exact-match pass links ticket that names the function", got == 1)
        check("exact-match did not link the unrelated plain_caller",
              session.run("""
                  MATCH (c:CodeNode {name: 'plain_caller'})-[:IMPLEMENTS]->(:Ticket {id: $t})
                  RETURN count(*) AS n""", t=TICKET).single()["n"] == 0)

        # backfill จากฝั่งตั๋ว: ตั๋วใหม่เอ่ยชื่อฟังก์ชัน → เฉพาะโหนดที่ถูกเอ่ยถูกผูก
        # (ในท่อจริง _create_graph_nodes เขียนตั๋วก่อน backfill เสมอ — จำลองลำดับเดียวกัน)
        from core.tools.neo4j_ops import backfill_implements_from_text
        session.run("MERGE (t:Ticket {id: $t})", t=TICKET2)
        n = backfill_implements_from_text(
            TICKET2, EPIC, "ปรับ helper_assert กับ plain_caller ให้รองรับเคสใหม่")
        check("ticket-side backfill links exactly the named functions", n == 2)
        check("ticket-side backfill actually created the edges",
              session.run("""
                  MATCH (:CodeNode)-[r:IMPLEMENTS]->(:Ticket {id: $t}) RETURN count(r) AS n
                  """, t=TICKET2).single()["n"] == 2)
        check("file-name-only ticket links nothing (SCRUM-45 over-fire fix)",
              backfill_implements_from_text(
                  "ZZEVAL-4", EPIC, "โค้ดที่รับผิดชอบ: fake_eval_module.py") == 0)

        # SCRUM-45 อาการ 2: ช่อง 🧪 ของ trace ต้องเห็นเทสระดับโค้ด (CodeNode VALIDATES)
        from core.tools.neo4j_ops import trace_code_impact
        trace_out = trace_code_impact("check_booking", epic_key=EPIC)
        check("trace shows code-level validating tests in the guard line",
              "test_check_booking()" in trace_out)
        check("exact name wins: seed is check_booking itself, not its test",
              "🎯 Impact Node: test_check_booking" not in trace_out)

        # SCRUM-45: ชื่อกำกวม (โผล่ในการ์ดเกินเพดาน) ต้องถูกข้ามทั้งตัว
        from core.tools.neo4j_ops import MAX_IMPLEMENTS_PER_NODE
        session.run("MATCH (:CodeNode)-[r:IMPLEMENTS]->() "
                    "WHERE startNode(r).node_id STARTS WITH '/zzeval/' DELETE r")
        for i in range(MAX_IMPLEMENTS_PER_NODE + 1):
            session.run("""
                MERGE (t:Ticket {id: $t}) SET t.summary = 'พูดถึง plain_caller ในการ์ดนี้ด้วย'
                WITH t MATCH (e:Ticket {id: $e}) MERGE (t)-[:HAS_PARENT]->(e)
                """, t=f"ZZEVAL-{20 + i}", e=EPIC)
        # doc_section ชื่อโดนเอ่ยในตั๋ว — ต้องไม่ถูกลาก
        session.run("""
            MERGE (d:CodeNode {node_id: '/zzeval/README.md::plain_caller_doc'})
            SET d.name = 'plain_caller', d.type = 'doc_section', d.file_path = '/zzeval/README.md'
            WITH d MATCH (e:Ticket {id: $e}) MERGE (d)-[:BELONGS_TO]->(e)
            """, e=EPIC)
        run_exact_match_pass(session, EPIC)
        amb = session.run("""
            MATCH (c:CodeNode {name: 'plain_caller'})-[r:IMPLEMENTS]->(:Ticket)
            RETURN count(r) AS n""").single()["n"]
        check("ambiguous name (over the per-node cap) links nothing", amb == 0)

        # SCRUM-44: callee ที่มีอยู่แค่ใน epic อื่น = ห้ามได้เส้น (เคสเทส PLRS → _seed_lot SCRUM-32)
        session.run("""
            MERGE (e:Ticket {id: 'ZZEVAL-10'})
            MERGE (f:CodeNode {node_id: '/zzeval/other/mod.py::zz_foreign'})
            SET f.name = 'zz_foreign', f.type = 'function', f.file_path = '/zzeval/other/mod.py'
            MERGE (f)-[:BELONGS_TO]->(e)
            """)
        ingest_code_to_graph([{
            "type": "function", "name": "zz_cross_caller", "file_path": FILE,
            "epic_key": EPIC, "parent_class": "", "docstring": "", "code_snippet": "",
            "ai_summary": "", "calls": ["zz_foreign"]}])
        cross = session.run("""
            MATCH (:CodeNode {name: 'zz_cross_caller'})-[r:CALLS]->(:CodeNode {name: 'zz_foreign'})
            RETURN count(r) AS n""").single()["n"]
        check("edge resolution never crosses epics", cross == 0)

        # SCRUM-44: method กับ function ชื่อเดียวกันในไฟล์เดียวกัน = คนละ node
        from tools.sync_code_pipeline import _node_id_for
        check("method and top-level function with the same name get distinct node_ids",
              _node_id_for({"file_path": FILE, "name": "check_area", "parent_class": "TestRoom"})
              != _node_id_for({"file_path": FILE, "name": "check_area", "parent_class": ""}))

        cleanup(session)
    driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
