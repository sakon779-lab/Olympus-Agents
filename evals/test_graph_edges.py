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
check("short name still reachable via its file basename",
      "f::go" in match_code_identifiers("แก้ที่ webapp/js/go.js บรรทัดเดียว", NODES))
check("basename does not match inside another filename",
      "f::go" not in match_code_identifiers("ปรับ logo.js ใหม่", NODES))
check("basename does not match a longer extension",
      "f::go" not in match_code_identifiers("อ่านค่าจาก go.json", NODES))
check("camelCase name matches",
      "f::renderShare" in match_code_identifiers("ปุ่มแชร์มาจาก renderShare", NODES))
check("empty text matches nothing", match_code_identifiers("", NODES) == [])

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

        # backfill จากฝั่งตั๋ว: ตั๋วใหม่เอ่ยชื่อไฟล์ → ทุกโหนดของไฟล์ถูกผูก
        # (ในท่อจริง _create_graph_nodes เขียนตั๋วก่อน backfill เสมอ — จำลองลำดับเดียวกัน)
        from core.tools.neo4j_ops import backfill_implements_from_text
        session.run("MERGE (t:Ticket {id: $t})", t=TICKET2)
        n = backfill_implements_from_text(TICKET2, EPIC, "รีวิวไฟล์ fake_eval_module.py ทั้งไฟล์")
        check("ticket-side backfill reports every node of a named file", n == 4)
        check("ticket-side backfill actually created the edges",
              session.run("""
                  MATCH (:CodeNode)-[r:IMPLEMENTS]->(:Ticket {id: $t}) RETURN count(r) AS n
                  """, t=TICKET2).single()["n"] == 4)

        cleanup(session)
    driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
