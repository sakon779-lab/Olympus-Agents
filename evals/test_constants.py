"""No-LLM checks for SCRUM-40: module constants + the rationale comment above them.

The question the card wants answerable: "ทำไม RIDER_AREA ห้ามเกิน 0.126?" — the number's only
explanation lives in the comment sitting on top of the assignment. These checks pin extraction
(Python AST + JS regex), the rationale sources (block above > JSDoc > trailing), the REFERENCES
wiring, and that constants never consult the LLM for their summary.

    python evals/test_constants.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.sync_code_pipeline import (  # noqa: E402
    parse_js_file,
    parse_python_file,
    process_extracted_nodes,
)

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def write_tmp(suffix, content):
    f = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False,
                                    encoding="utf-8", dir=tempfile.gettempdir())
    f.write(content)
    f.close()
    return f.name


print("== python constants ==")
PY = '''
# วัดจาก sample 300 คู่ — ต่ำกว่านี้ผู้ใช้บ่นว่าจับคู่มั่ว
# ปรับครั้งล่าสุด 2026-07
MATCH_FLOOR = 0.42

RIDER_AREA = 0.126  # เพดานสัดส่วนพื้นที่ต่อคน ตามกฎความปลอดภัย

MAX_RETRIES: int = 3

lowercase_setting = 10
_PRIVATE_CAP = 5

def guess_room(pair):
    return pair.score >= MATCH_FLOOR

class Sizer:
    INNER_CAP = 99  # class-level — ไม่ใช่ contract ระดับโมดูล
'''
py_path = write_tmp(".py", PY)
entries = parse_python_file(py_path, "ZZEVAL-1")
consts = {e["name"]: e for e in entries if e["type"] == "constant"}
funcs = {e["name"]: e for e in entries if e["type"] == "function"}
check("UPPER_CASE assignments become constants (incl. annotated)",
      set(consts) == {"MATCH_FLOOR", "RIDER_AREA", "MAX_RETRIES"})
check("multi-line comment block above is the rationale",
      "sample 300 คู่" in consts["MATCH_FLOOR"]["docstring"]
      and "2026-07" in consts["MATCH_FLOOR"]["docstring"])
check("trailing comment is the rationale when nothing sits above",
      "เพดานสัดส่วน" in consts["RIDER_AREA"]["docstring"])
check("value captured verbatim", consts["MATCH_FLOOR"]["value"] == "0.42")
check("lowercase and _PRIVATE names are not constants",
      "lowercase_setting" not in consts and "_PRIVATE_CAP" not in consts)
check("class-level UPPER_CASE is not a module constant", "INNER_CAP" not in consts)
check("function referencing a constant gets references",
      funcs["guess_room"].get("references") == ["MATCH_FLOOR"])
os.unlink(py_path)

print("== js constants ==")
JS = '''
// เพดานค่าใช้จ่ายรายวัน กัน bot ยิงจนบิลบาน
export const DAILY_SPEND_CAP = 500;

/** โฮสต์ที่อนุญาตให้ redirect */
const ALLOWED_HOSTS = ['deco.app', 'cdn.deco.app'];

const RATE_LIMIT = 30; // ครั้ง/นาที ต่อ ip

const BUY_HANDLER = () => submit();

function checkSpend(total) {
  return total <= DAILY_SPEND_CAP;
}
'''
js_path = write_tmp(".js", JS)
entries = parse_js_file(js_path, "ZZEVAL-1")
consts = {e["name"]: e for e in entries if e["type"] == "constant"}
funcs = {e["name"]: e for e in entries if e["type"] == "function"}
check("js const UPPER_CASE become constants",
      set(consts) == {"DAILY_SPEND_CAP", "ALLOWED_HOSTS", "RATE_LIMIT"})
check("// block above is the rationale",
      "กัน bot" in consts["DAILY_SPEND_CAP"]["docstring"])
check("/** */ above works too", "โฮสต์ที่อนุญาต" in consts["ALLOWED_HOSTS"]["docstring"])
check("trailing // is the rationale fallback",
      "ครั้ง/นาที" in consts["RATE_LIMIT"]["docstring"])
check("semicolon stripped from value", consts["DAILY_SPEND_CAP"]["value"] == "500")
check("const UPPER arrow function is a function, not a constant",
      "BUY_HANDLER" not in consts and "BUY_HANDLER" in funcs)
check("js function referencing a constant gets references",
      funcs["checkSpend"].get("references") == ["DAILY_SPEND_CAP"])
os.unlink(js_path)

print("== deterministic summary (no LLM) ==")
node = {"type": "constant", "name": "MATCH_FLOOR", "value": "0.42",
        "docstring": "วัดจาก sample 300 คู่", "code_snippet": "MATCH_FLOOR = 0.42",
        "file_path": "/x.py", "epic_key": "ZZEVAL-1", "parent_class": "", "calls": []}
out = process_extracted_nodes([node])[0]
check("constant summary composed from value + rationale, not the LLM",
      out["ai_summary"] == "Constant MATCH_FLOOR = 0.42. วัดจาก sample 300 คู่"
      and "Failed to generate" not in out["ai_summary"])

# ── graph tier: REFERENCES edge + stored value ──────────────────────────────
print("== graph tier (Neo4j) ==")
from neo4j import GraphDatabase  # noqa: E402
from core.config import settings  # noqa: E402
from tools.sync_code_pipeline import ingest_code_to_graph  # noqa: E402

FILE = "/zzeval/const_module.py"
try:
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    with driver.session() as s:
        s.run("RETURN 1")
except Exception as e:
    print(f"  SKIP Neo4j unreachable ({e}) — graph-tier checks NOT run")
    driver = None

if driver:
    NODES = [
        {"type": "constant", "name": "ZZ_CAP", "file_path": FILE, "epic_key": "ZZEVAL-1",
         "parent_class": "", "docstring": "เหตุผลทดสอบ", "value": "500",
         "code_snippet": "ZZ_CAP = 500", "ai_summary": "Constant ZZ_CAP = 500.", "calls": []},
        {"type": "function", "name": "zz_check", "file_path": FILE, "epic_key": "ZZEVAL-1",
         "parent_class": "", "docstring": "", "code_snippet": "", "ai_summary": "",
         "calls": [], "references": ["ZZ_CAP"]},
    ]
    with driver.session() as s:
        s.run("MATCH (c:CodeNode) WHERE c.node_id STARTS WITH '/zzeval/' DETACH DELETE c")
        ingest_code_to_graph(NODES)
        row = s.run("""
            MATCH (f:CodeNode {name: 'zz_check'})-[:REFERENCES]->(k:CodeNode {name: 'ZZ_CAP'})
            RETURN k.value AS value, k.type AS type
            """).single()
        check("REFERENCES edge created function → constant", row is not None)
        check("constant node stores its value", row and row["value"] == "500")
        s.run("MATCH (c:CodeNode) WHERE c.node_id STARTS WITH '/zzeval/' DETACH DELETE c")
        s.run("MATCH (t:Ticket) WHERE t.id STARTS WITH 'ZZEVAL-' DETACH DELETE t")
    driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
