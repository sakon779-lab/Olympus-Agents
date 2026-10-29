# -*- coding: utf-8 -*-
"""SCRUM-51: ทุกชนิดคำตอบ (code / test case / test script / test result) ต้องมี reference

หลักที่คุม: reference ต้องถูก "บันทึก" ตอน ingest ไม่ใช่ "ประกอบขึ้นใหม่" ตอนตอบ —
และ node เก่าที่ยังไม่มีเลขบรรทัด ต้องได้ path เฉยๆ ไม่ใช่เลขมั่ว

graph tier ใช้ node ZZREF-* สร้างแล้วลบทิ้งเสมอ
"""
import os
import json
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# ── 1) ingester เก็บเลขบรรทัดทุกชนิด ─────────────────────────────────────────
print("== ingester captures line numbers for every node type ==")
from tools.sync_code_pipeline import parse_file
import tempfile, os

PY_SRC = '''"""module header doc"""
# a rationale comment
LIMIT = 42

def alpha():
    """docstring"""
    return LIMIT


class Box:
    def beta(self):
        return 1
'''
with tempfile.TemporaryDirectory() as td:
    py_path = os.path.join(td, "sample.py")
    with open(py_path, "w", encoding="utf-8") as f:
        f.write(PY_SRC)
    entries = {(e["type"], e["name"]): e for e in parse_file(py_path, "ZZREF-1")}

    e = entries[("function", "alpha")]
    check("python function has its true line", e["lineno"] == 5 and e["end_lineno"] >= 7)
    check("python class has a line", entries[("class", "Box")]["lineno"] == 10)
    check("python constant has a line", entries[("constant", "LIMIT")]["lineno"] == 3)
    check("module header starts at line 1", entries[("module", "sample.py")]["lineno"] == 1)

    js_path = os.path.join(td, "sample.js")
    with open(js_path, "w", encoding="utf-8") as f:
        f.write("// header\n\nconst CAP = 9;\n\nfunction go() {\n  return CAP;\n}\n")
    js = {(e["type"], e["name"]): e for e in parse_file(js_path, "ZZREF-1")}
    check("js function has its true line", js[("function", "go")]["lineno"] == 5)
    check("js constant has its true line", js[("constant", "CAP")]["lineno"] == 3)

    md_path = os.path.join(td, "sample.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("intro line\n\n# First\nbody\n\n# Second\nmore\n")
    md = {e["name"]: e for e in parse_file(md_path, "ZZREF-1")}
    check("md section line points at its heading area", md["Second"]["lineno"] >= 6)

# ── 2) _code_ref: บรรทัดมีก็ใส่ ไม่มีก็ path เฉยๆ ────────────────────────────
print("== _code_ref formats honestly ==")
from core.tools.neo4j_ops import _code_ref

check("range", _code_ref("a/b.py", 10, 20) == "a/b.py:10-20")
check("single line", _code_ref("a/b.py", 10, 10) == "a/b.py:10")
check("legacy node without lines -> bare path, no invented numbers",
      _code_ref("a/b.py", None, None) == "a/b.py")

# ── 3) test-result sync เก็บ robot_file/lineno (ไม่ทิ้งแล้ว) ─────────────────
print("== robot result rows carry their script reference ==")
from tools.sync_test_results import _collect_tests


class FakeTest:
    def __init__(self, name, lineno):
        self.name = name
        self.lineno = lineno
        self.status = "PASS"
        self.elapsedtime = 1200
        self.message = ""


class FakeSuite:
    def __init__(self, source, tests, suites=()):
        self.source = source
        self.tests = tests
        self.suites = list(suites)


rows = []
_collect_tests(FakeSuite(r"D:\qa\tests\ZZREF-9.robot",
                         [FakeTest("TC-001 Should Work", 17)]), rows)
check("row keeps the .robot path", rows[0]["robot_file"] == r"D:\qa\tests\ZZREF-9.robot")
check("row keeps the test's line number", rows[0]["robot_lineno"] == 17)
check("tc_uid still resolved from the same source", rows[0]["tc_uid"] == "ZZREF-9::TC-001")

# ── 4) graph tier: ผลค้นทุกเส้นมี 🔗 ────────────────────────────────────────
print("== graph tier: every search line carries a reference ==")
from neo4j import GraphDatabase
from core.tools.neo4j_ops import (search_code_graph, search_test_cases_by_vector,
                                  trace_code_impact, get_test_results)
import core.llm_client as llm_client

DIM = 1024
V = [1.0] + [0.0] * (DIM - 1)

driver = GraphDatabase.driver(settings.NEO4J_URI,
                              auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
WIPE = ("MATCH (n) WHERE coalesce(n.id,'') STARTS WITH 'ZZREF' "
        "OR coalesce(n.chunk_id,'') STARTS WITH 'ZZREF' "
        "OR coalesce(n.node_id,'') STARTS WITH 'ZZREF' "
        "OR coalesce(n.tc_uid,'') STARTS WITH 'ZZREF' "
        "OR coalesce(n.run_id,'') STARTS WITH 'ZZREF' DETACH DELETE n")

try:
    with driver.session() as s:
        s.run(WIPE)
        s.run("MERGE (e:Ticket {id:'ZZREF-1'}) SET e.summary='epic', e.status='To Do', e.type='Epic'")
        s.run("MERGE (c:CodeNode {node_id:'ZZREF/x.py::calc'}) "
              "SET c.name='zzref_calc', c.type='function', c.file_path='ZZREF/x.py', "
              "    c.lineno=30, c.end_lineno=44, c.ai_summary='calculates', c.embedding=$v "
              "MERGE (ch:CodeChunk {chunk_id:'ZZREF/x.py::calc::0'}) "
              "SET ch.text='def calc(): ...', ch.embedding=$v "
              "MERGE (c)-[:HAS_CHUNK]->(ch) "
              "MERGE (e:Ticket {id:'ZZREF-1'}) MERGE (c)-[:BELONGS_TO]->(e)", v=V)
        s.run("MERGE (tc:TestCase {tc_uid:'ZZREF-1::TC-001'}) "
              "SET tc.tc_id='TC-001', tc.title='zzref case', tc.is_automated=true, "
              "    tc.embedding=$v, tc.source_csv='D:/designs/ZZREF-1.csv', "
              "    tc.robot_file='D:/qa/ZZREF-1.robot', tc.robot_lineno=12 "
              "MERGE (t:Ticket {id:'ZZREF-1'}) MERGE (tc)-[:VALIDATES]->(t)", v=V)
        s.run("MERGE (r:TestRun {run_id:'ZZREF-run-1'}) "
              "SET r.source='jenkins', r.build_number=99, r.started_at='2026-08-22T00:00:00', "
              "    r.log_url='http://jenkins/job/x/99/', r.passed=1, r.failed=0, r.total=1 "
              "WITH r MATCH (tc:TestCase {tc_uid:'ZZREF-1::TC-001'}) "
              "MERGE (r)-[e:EXECUTED]->(tc) "
              "SET e.status='PASS', e.duration_s=1.0, e.robot_file='D:/qa/ZZREF-1.robot', "
              "    e.robot_lineno=12, e.test_name='TC-001 zzref'")
    time.sleep(3)

    out = search_code_graph(V, question_text="zzref_calc", top_k=3, epic_key="ZZREF-1")
    check("code result cites path:lines", "🔗 Reference: ZZREF/x.py:30-44" in out)

    out = trace_code_impact("zzref_calc", top_k=3, epic_key="ZZREF-1")
    check("impact trace cites path:lines", "🔗 Reference: ZZREF/x.py:30-44" in out)

    # neo4j_ops ทำ `from core.llm_client import get_text_embedding` ที่หัวไฟล์ — ต้อง stub
    # ที่ชื่อ local ของมัน ไม่ใช่ที่ llm_client (stub ผิดตัวแล้วเทสจะยิง Ollama จริง)
    import core.tools.neo4j_ops as neo4j_ops_mod
    orig = neo4j_ops_mod.get_text_embedding
    neo4j_ops_mod.get_text_embedding = lambda text, model=None: V
    try:
        tc_out = json.loads(search_test_cases_by_vector("zzref case", top_k=3,
                                                        issue_key="ZZREF-1"))
    finally:
        neo4j_ops_mod.get_text_embedding = orig
    row = tc_out["data"][0]
    refs = row.get("References") or {}
    check("test case cites its Jira ticket URL",
          any("/browse/ZZREF-1" in u for u in refs.get("jira", [])))
    check("test case cites the design CSV it came from",
          refs.get("design_csv") == "D:/designs/ZZREF-1.csv")
    check("test case cites its robot script with line",
          refs.get("robot") == "D:/qa/ZZREF-1.robot:12")

    runs = json.loads(get_test_results("ZZREF-1", limit=1))
    run = runs["runs"][0]
    check("test result carries the Jenkins log_url", run["log_url"] == "http://jenkins/job/x/99/")
    check("each executed case carries its robot ref",
          run["results"][0].get("robot_ref") == "D:/qa/ZZREF-1.robot:12")

finally:
    with driver.session() as s:
        s.run(WIPE)
    driver.close()

# ── 5) TestCase sync จาก CSV บันทึก source_csv ───────────────────────────────
print("== Athena CSV sync records where each case came from ==")
import inspect
from tools import sync_test_pipeline as stp

src = inspect.getsource(stp.sync_test_pipeline)
check("sync stores the absolute CSV path on the node",
      "source_csv" in src and "abspath" in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
