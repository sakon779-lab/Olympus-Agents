# -*- coding: utf-8 -*-
"""ด่านที่ repo ประกาศ ต้องได้ interpreter ตัวเดียวกับที่ Olympus รันอยู่

ทำไมมีไฟล์นี้ (31 ต.ค. 2026): `run_repo_gates` รันคำสั่งของ repo ด้วย `shell=True` และ
`python` ใน shell = **system python** ไม่ใช่ venv ของ Olympus — เพราะการเรียก
`.venv/Scripts/python.exe` ตรงๆ ไม่ได้ใส่ venv ลง PATH เหมือน `activate` ผลคือด่าน
`python -m pytest` ของ repo ปลายทางตอบ `ModuleNotFoundError` แล้ว `ok=False`
ซึ่ง**อ่านไม่ต่างจากเทสแดง** วัดจริงวันนั้น: ด่าน pytest ของ PLRS-scaffold แดงด้วยสาเหตุนี้
ทั้งที่เทสในนั้น 138 ตัวเขียวหมด (และของ payment 21 ตัวเขียวหมด)

ด่านนี้เรียก `run_repo_gates` ตัวจริง ไม่ได้เขียนกฎของมันขึ้นมาใหม่ และถามคำถามที่ตอบได้
ด้วยพฤติกรรมเท่านั้น: **คำสั่งที่ repo ประกาศ เห็น python ตัวไหน**
"""
import io
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.tools.repo_gates import run_repo_gates  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, extra))


def workspace(gates):
    d = tempfile.mkdtemp(prefix="gates_interp_")
    os.makedirs(os.path.join(d, ".olympus"))
    io.open(os.path.join(d, ".olympus", "gates.json"), "w", encoding="utf-8").write(
        json.dumps({"gates": gates}, ensure_ascii=False))
    return d


def result_for(gates, timeout=60):
    return run_repo_gates(workspace(gates), timeout=timeout)


print("== ด่านเห็น interpreter ตัวเดียวกับที่ Olympus รันอยู่ ==")
# คำสั่งนี้พิมพ์ sys.executable ของ python ที่ shell หา ได้ ถ้าเป็น system python ค่าจะไม่ตรง
r = result_for([{"name": "which-python",
                 "run": 'python -c "import sys; print(sys.executable)"'}])
got = (r["results"][0]["output"] or "").strip().splitlines()
seen = got[-1] if got else ""
check("ด่านรันผ่าน", r["results"][0]["status"] == "passed", r["results"][0]["output"][:200])
check("python ที่ด่านเห็น = sys.executable ของ Olympus",
      os.path.normcase(seen) == os.path.normcase(sys.executable),
      "\n       ด่านเห็น : %s\n       ควรเป็น  : %s" % (seen, sys.executable))

print("== dependency ของ Olympus เรียกได้จากในด่าน ==")
# ถ้า PATH ไม่ถูกใส่ ด่านแบบนี้คือสิ่งที่พังจริงใน PLRS/payment
r = result_for([{"name": "import-dep",
                 "run": 'python -c "import pytest; print(\'dep ok\')"'}])
check("ด่านที่ import dependency ผ่าน", r["results"][0]["status"] == "passed",
      (r["results"][0]["output"] or "")[:200])

print("== ใส่ PATH แล้วต้องไม่กลบของเดิม ==")
r = result_for([{"name": "git-still-there", "run": "git --version"}])
check("executable อื่นบน PATH ยังเรียกได้", r["results"][0]["status"] == "passed",
      (r["results"][0]["output"] or "")[:200])

print("== ยังจับความพังจริงได้ (PATH ไม่ได้ทำให้ทุกอย่างเขียว) ==")
r = result_for([{"name": "must-fail", "run": 'python -c "import sys; sys.exit(1)"'}])
check("คำสั่งที่ exit 1 ยัง failed", r["results"][0]["status"] == "failed")
check("ok=False เมื่อมีด่าน failed", r["ok"] is False)

r = result_for([{"name": "ok", "run": 'python -c "pass"'}])
check("คำสั่งที่ exit 0 ยัง passed", r["results"][0]["status"] == "passed")

print("== repo ที่ไม่ประกาศด่าน ยังรายงานว่าไม่ได้ประกาศ ==")
d = tempfile.mkdtemp(prefix="gates_none_")
r = run_repo_gates(d)
check("declared=False", r["declared"] is False)

print("== คำสั่งที่ไม่ใช่ python ก็ยังได้ PATH ที่ใช้งานได้ ==")
# ไม่ได้ผูกกับ python: ด่านของ repo อื่นเป็น node/npm/godot ได้ และต้องไม่ถูก PATH ใหม่ทำพัง
base = subprocess.run("git --version", shell=True, capture_output=True, text=True)
check("git บน PATH เดิมก็ทำงาน (กันกรณี environment เพี้ยนเอง)", base.returncode == 0)

print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
print("ALL GREEN" if FAIL == 0 else "RED")
sys.exit(1 if FAIL else 0)
