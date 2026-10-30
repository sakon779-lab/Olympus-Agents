# -*- coding: utf-8 -*-
"""Early blast radius (design-time) — advisory จาก files_to_touch, ห้ามเป็น gate ห้ามทำ chain สะดุด"""
import json
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Prometheus"

import tools.blast_radius as br

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# contract dir ปลอม — ไม่พึ่งไฟล์จริง
tmp = tempfile.mkdtemp(prefix="early_blast_")
orig_base = settings.BASE_WORKSPACE_DIR
settings.BASE_WORKSPACE_DIR = tmp
# ถามที่เดียวกับที่โค้ดจริงถามว่า contract อยู่ไหน — ไม่ประกอบ path เอง ไม่งั้นวันที่ย้ายที่อยู่
# fixture จะยังสร้างโฟลเดอร์เก่าต่อไป แล้วเทสก็ยังเขียวทั้งที่ทดสอบ layout ที่ไม่มีอยู่แล้ว
from core.contract_store import contract_dir, contract_path  # noqa: E402
os.makedirs(contract_dir())

CALLS = []
orig_blast = br.blast_radius


def blast_spy(key, paths):
    CALLS.append((key, paths))
    return "## 💥 Blast radius — X\n**Changed functions (2):** `a`, `b`"


br.blast_radius = blast_spy
try:
    print("== contract มี files_to_touch -> advisory พร้อมหัว design-time ==")
    with open(contract_path("TEST-1"), "w", encoding="utf-8") as f:
        json.dump({"files_to_touch": ["src/a.py", "templates/b.html", "", 42]}, f)
    out = br.early_advisory("TEST-1")
    check("blast walked from the declared files (junk entries dropped)",
          CALLS == [("TEST-1", ["src/a.py", "templates/b.html"])])
    check("header says design-time and PLAN-not-diff", "design-time" in out and "PLAN, not a diff" in out)
    check("underlying report body carried over, old header dropped",
          "Changed functions" in out and out.count("##") == 1)

    print("== ไม่มีอะไรให้พูด -> คืนว่าง (ไม่โพสต์ comment เปล่า) ==")
    CALLS.clear()
    with open(contract_path("TEST-2"), "w", encoding="utf-8") as f:
        json.dump({"summary": "no files field"}, f)
    check("no files_to_touch -> empty", br.early_advisory("TEST-2") == "" and CALLS == [])
    check("no contract at all -> empty", br.early_advisory("TEST-404") == "")
finally:
    br.blast_radius = orig_blast
    settings.BASE_WORKSPACE_DIR = orig_base

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
