"""No-LLM gate: ชื่อ top-level ซ้ำในไฟล์เดียว + full sync ห้ามรายงานสำเร็จบน path ที่ไม่มีอยู่

**ที่เจอจริง (29 ต.ค. 2026)** `agents/apollo/agent.py` นิยาม `sync_codebase_to_graph`
**สองครั้ง** (บรรทัด 28 และ 374) python ใช้ใบหลัง ใบแรกตายเงียบ และใบหลังคือใบที่
ไม่มี default, ไม่มี fallback ไป workspace และไม่มี try/except

ลูกโซ่ที่ตามมา: MCP tool โฆษณาว่า `target_directory` ไม่ส่งก็ได้ ("uses default workspace")
ค่าที่ส่งมาจริงคือ `""` → `scan_codebase("")` log `❌ Path not found` แล้วคืน **0 โหนด**
→ `run_full_sync_pipeline` เดินต่อจนปิดท้าย `✅✅✅ SYNC PIPELINE COMPLETED SUCCESSFULLY`
ผู้เรียกได้คำว่าสำเร็จ จาก sync ที่ไม่ได้ sync อะไรเลย — error ถูก log แล้วถูกทิ้ง
[[feedback-green-is-not-evidence]]

ด่านนี้คุมสองชั้น: **ชนิดของบั๊ก** (นิยามซ้ำในไฟล์เดียว กวาดทุกไฟล์ด้วย AST ไม่ใช่เทียบ
ชื่อฟังก์ชันที่เคยผิด) และ **อาการ** (path ที่ไม่มีอยู่ต้องหยุด ไม่ใช่สแกนศูนย์แล้วบอกว่าผ่าน)

    python evals/test_no_shadowed_defs.py
"""
import ast
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".claude", "logs"}

failures = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)
        if detail:
            print("       " + detail)


def duplicate_top_level(src):
    """ชื่อ top-level ที่ถูกนิยามซ้ำในไฟล์เดียว -> {ชื่อ: จำนวน}

    นับเฉพาะลูกตรงๆ ของ module เพราะการนิยามซ้ำใน `if`/`try` คือ fallback ที่ตั้งใจ
    (เช่นเลือกตาม platform) ไม่ใช่การเผลอเขียนทับ
    """
    counts = collections.Counter()
    for node in ast.parse(src).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[node.name] += 1
    return {k: v for k, v in counts.items() if v > 1}


print("== ไม่มีไฟล์ไหนนิยามชื่อ top-level ซ้ำ (ใบหลังทับใบหน้าเงียบๆ) ==")
dups, scanned = [], 0
for base, dirs, names in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for n in names:
        if not n.endswith(".py"):
            continue
        path = os.path.join(base, n)
        try:
            found = duplicate_top_level(open(path, encoding="utf-8").read())
        except (OSError, SyntaxError, UnicodeDecodeError) as e:
            dups.append("%s: อ่าน/parse ไม่ได้ (%s)" % (os.path.relpath(path, ROOT), e))
            continue
        scanned += 1
        for name, count in sorted(found.items()):
            dups.append("%s: %s นิยาม %d ครั้ง" % (os.path.relpath(path, ROOT), name, count))

check("ตัวจับเดินถึงไฟล์จริง", scanned >= 40, "parse ได้ %d ไฟล์" % scanned)
check("ไม่มีชื่อซ้ำ", not dups, "\n       ".join(dups[:10]))

print("\n== ตัวจับเห็นรูปแบบ ไม่ใช่จำชื่อฟังก์ชันที่เคยผิด ==")
check("จับ def ซ้ำ", duplicate_top_level("def f():\n    pass\n\n\ndef f():\n    pass\n") == {"f": 2})
check("จับ class ซ้ำ", duplicate_top_level("class C:\n    pass\n\n\nclass C:\n    pass\n") == {"C": 2})
check("ปล่อย method ชื่อเดียวกันใน class ต่างกัน",
      duplicate_top_level("class A:\n    def go(self):\n        pass\n\n\n"
                          "class B:\n    def go(self):\n        pass\n") == {})
check("ปล่อย fallback ที่ตั้งใจ (นิยามใน try/except)",
      duplicate_top_level("try:\n    def f():\n        pass\nexcept Exception:\n"
                          "    def f():\n        pass\n") == {})

print("\n== tool ที่โฆษณา default ต้องมี default จริง ==")
import inspect  # noqa: E402

from agents.apollo.agent import TOOLS  # noqa: E402

sig = inspect.signature(TOOLS["sync_codebase_to_graph"])
check("sync_codebase_to_graph: epic_key มี default", sig.parameters["epic_key"].default != inspect.Parameter.empty,
      str(sig))
check("sync_codebase_to_graph: target_directory ไม่ส่งก็ได้ (MCP docstring สัญญาไว้)",
      sig.parameters["target_directory"].default != inspect.Parameter.empty, str(sig))

print("\n== full sync บน path ที่ไม่มีอยู่ ต้องหยุด ไม่ใช่สแกนศูนย์แล้วบอกว่าผ่าน ==")
from tools.sync_code_pipeline import run_full_sync_pipeline  # noqa: E402

for bad in ("", None, os.path.join(ROOT, "no-such-dir-zzz"), ROOT + os.sep + "core" + os.sep + "config.py"):
    raised = False
    try:
        run_full_sync_pipeline(bad, "SCRUM-32")
    except ValueError:
        raised = True
    except Exception as e:                      # ขอเฉพาะ ValueError — อย่างอื่นแปลว่าไปไกลเกินด่าน
        raised = False
        print("       (ได้ %s แทน ValueError)" % type(e).__name__)
    check("หยุดที่ %r" % (bad if bad in ("", None) else os.path.basename(str(bad)),), raised)

print()
if failures:
    print("%d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("all checks passed")
