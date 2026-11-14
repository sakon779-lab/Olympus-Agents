# -*- coding: utf-8 -*-
"""No-LLM eval: path ของ design contract ต้องมาจาก core/contract_store.py ที่เดียว

วัดได้ 30 ต.ค. 2026: **7 ที่** คำนวณ path นี้เองแยกกัน หกที่เขียนสูตรเดียวกันซ้ำคำต่อคำ
ส่วน Artemis ใช้ `dirname(workspace)` ซึ่งเป็นสูตรคนละสูตรที่บังเอิญได้คำตอบเดียวกัน — ตระกูล
เดียวกับที่ `.env` มี 10 คนหาแล้ว worktree อ่านของเก่าสามเดือนโดยไม่มีใครรู้
ดู [[feedback-second-list-drift]]

ด่านนี้บังคับ **invariant ไม่ใช่ allowlist**: ไฟล์ไหนประกอบ path ของ contract เอง ต้องอ้าง
contract_store ด้วย ไฟล์ใหม่จึงติดด่านอัตโนมัติโดยไม่ต้องมีใครมาเติมชื่อลงรายการ (รายการชื่อ
คือของที่ลืมตาม ซึ่งเป็นบั๊กที่ด่านนี้มีไว้จับ)

    python evals/test_contract_path_single_source.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.contract_store import (contract_dir, contract_dir_in, contract_md_path,  # noqa: E402
                                 contract_path, contract_path_in, design_branch)
from core.config import settings  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()


def settings_ws():
    return settings.AGENT_WORKSPACE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Q = chr(34) + chr(39)          # ไม่พิมพ์ quote ตรงๆ — ชั้น escape กินมันหายมาแล้วหลายรอบ
STORE = os.path.join("core", "contract_store.py")
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".claude", "logs"}

# บรรทัดที่ "ประกอบ path ของ contract เอง" = เอาชื่อโฟลเดอร์ไปต่อกับอะไรใน os.path.join
# ทั้งชื่อโฟลเดอร์เก่า (design_contracts) และใหม่ (".olympus", "contracts") — ย้ายที่อยู่ 1 พ.ย. 2026
_BUILDS = re.compile(r"os[.]path[.]join[^#\n]*[" + Q + r"](?:design_contracts|contracts)[" + Q + r"]")

failures = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        failures.append(name)
        if detail:
            print("        " + str(detail)[:400])


def builds_path(line):
    """บรรทัดนี้ประกอบ path ของ contract เองมั้ย — ตัวที่เทสด้านล่างคือตัวเดียวกับที่กวาดจริง
    ไม่ใช่สำเนาของเงื่อนไข"""
    if line.lstrip().startswith("#"):
        return False
    # an eval's recorded fixtures (evals/fixtures/<card>/contracts/v1.json) are copies of the
    # past, not the store — reading them is the point of a replay (14 Nov 2026)
    if "FX" in line.split("os.path.join", 1)[-1][:12] or "fixtures" in line:
        return False
    return bool(_BUILDS.search(line))


print("== ตัวจับเอง: ของที่ต้องจับ และของที่ต้องปล่อย ==")
for s in ['path = os.path.join(settings.BASE_WORKSPACE_DIR, "design_contracts", f"{k}.json")',
          "d = os.path.join(os.path.dirname(workspace), 'design_contracts')",
          'os.path.join(root, "design_contracts", name)',
          'p = os.path.join(workspace, ".olympus", "contracts", f"{k}.json")']:
    check("จับ: " + s[:62], builds_path(s))
for s in ['# contracts sit in design_contracts beside the workspace',
          '    """Reads design_contracts/<issue_key>.json and upserts it"""',
          'f"⚠️ {key}: design_contracts/{key}.json differs from the published "',
          "path = contract_path(issue_key)",
          'os.path.join(settings.BASE_WORKSPACE_DIR, "PLRS-scaffold")',
          'FX = os.path.join(os.path.dirname(__file__), "fixtures", "onode29", "contracts")',
          'glob.glob(os.path.join(FX, "contracts", "v*.json"))']:
    check("ปล่อย: " + s[:62], not builds_path(s))

print("\n== กวาดทั้งรีโป ==")
scanned, offenders = 0, []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
    for fn in filenames:
        if not fn.endswith(".py"):
            continue
        rel = os.path.relpath(os.path.join(dirpath, fn), ROOT)
        scanned += 1
        if rel == STORE:
            continue
        try:
            src = open(os.path.join(dirpath, fn), encoding="utf-8").read()
        except OSError:
            continue
        hits = [i + 1 for i, ln in enumerate(src.splitlines()) if builds_path(ln)]
        if hits and "contract_store" not in src:
            offenders.append("%s:%s" % (rel, hits[:3]))

check("กวาดไฟล์จริงไม่ใช่กวาดลม (>= 60 ไฟล์)", scanned >= 60, "สแกนได้ %d" % scanned)
check("ไม่มีไฟล์ไหนประกอบ path ของ contract เองโดยไม่อ้าง contract_store", not offenders,
      "\n        ".join(offenders) + "\n        -> import จาก core.contract_store แทน")

print("\n== resolver ตอบถูก ==")
check("contract_path ตัด -DESIGN และ upper ให้", contract_path("plrs-50-design")
      == contract_path("PLRS-50"))
check("ลงท้าย .json", contract_path("PLRS-50").endswith("PLRS-50.json"))
check("คู่ .md ชื่อเดียวกัน", contract_md_path("PLRS-50").endswith("PLRS-50.md"))
check("contract_path อยู่ใน contract_dir", os.path.dirname(contract_path("X-1")) == contract_dir())
check("contract_dir_in อยู่ใน workspace ที่ส่งมา (.olympus/contracts) ไม่ใช่ค่าใน settings",
      contract_dir_in(os.path.join("Z:", "nowhere", "repo_Agent"))
      == os.path.join("Z:", "nowhere", "repo_Agent", ".olympus", "contracts"))
check("contract_path_in ก็ตัด -DESIGN เหมือนกัน",
      contract_path_in("Z:/x/repo", "plrs-50-DESIGN").endswith("PLRS-50.json"))
check("contract_dir ของ agent ปัจจุบันอยู่ใน workspace ของมันเอง",
      contract_dir() == contract_dir_in(settings_ws()))
check("design_branch คือ branch ที่ Hephaestus resume ได้ (feature/<KEY>-hephaestus-*)",
      design_branch("plrs-50-design") == "feature/PLRS-50-hephaestus-design")

print("\n== contract_dir อ่าน settings ตอนเรียก ไม่ใช่ตอน import ==")
# ถ้าค้างค่าตอน import เทสที่สลับ BASE_WORKSPACE_DIR เป็น tmpdir จะไปอ่านโฟลเดอร์จริงเงียบๆ
orig = settings.BASE_WORKSPACE_DIR
try:
    settings.BASE_WORKSPACE_DIR = os.path.join("Q:", "faked")
    check("เปลี่ยน BASE_WORKSPACE_DIR แล้ว contract_dir ตามไปด้วย",
          contract_dir().startswith(os.path.join("Q:", "faked"))
          and contract_dir().endswith(os.path.join(".olympus", "contracts")), contract_dir())
finally:
    settings.BASE_WORKSPACE_DIR = orig
check("คืนค่าเดิมแล้ว", contract_dir().startswith(orig))

print()
if failures:
    print("❌ %d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("✅ all checks passed")
