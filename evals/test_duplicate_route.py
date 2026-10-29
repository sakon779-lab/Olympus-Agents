# -*- coding: utf-8 -*-
"""SCRUM-64: route เดียวกันห้ามถูกลงทะเบียนสองไฟล์

เคสจริง (SCRUM-37 รอบ 11): endpoint /api/v1/users/{user_id}/loyalty ถูกเขียนทั้งใน main.py
(@app.get ตรงๆ) และใน routers/loyalty.py (router prefix /api/v1/users + /{user_id}/loyalty)
FastAPI ใช้ตัวที่ลงทะเบียนทีหลัง อีกตัวกลายเป็น dead code ที่ดูเหมือนยังมีชีวิต — gate 3 จับได้
แต่เป็นการจับหลังงานเสร็จหมดแล้ว ควรจับตั้งแต่ตอนเขียน
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hephaestus"

import core.tools.file_ops as fo

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


ws = tempfile.mkdtemp(prefix="dupe_route_")
src = os.path.join(ws, "src")
os.makedirs(os.path.join(src, "routers"))

ROUTER = '''from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/users", tags=["loyalty"])


@router.get("/{user_id}/loyalty")
def get_loyalty(user_id: int):
    return {}
'''
with open(os.path.join(src, "routers", "loyalty.py"), "w", encoding="utf-8") as f:
    f.write(ROUTER)

MAIN_DUP = '''from fastapi import FastAPI

app = FastAPI()


@app.get("/api/v1/users/{user_id}/loyalty")
def get_loyalty(user_id: int):
    return {}
'''
err = fo._python_write_guard(os.path.join(src, "main.py"), MAIN_DUP, "") or ""
print("== route ชนกันข้ามไฟล์ (prefix ประกอบแล้วเท่ากัน) -> REJECT ==")
check("duplicate route across files -> REJECTED", "REJECTED" in err and "already registers" in err)
check("...names the method and the composed path", "GET /api/v1/users/{user_id}/loyalty" in err)
check("...names the other file", "loyalty.py" in err)
check("...and says which copy to keep", "ONE place" in err)

print("== path คนละเส้น -> ผ่าน ==")
MAIN_OK = MAIN_DUP.replace("/api/v1/users/{user_id}/loyalty", "/api/v1/health")
check("different path -> ALLOWED", not (fo._python_write_guard(os.path.join(src, "main.py"), MAIN_OK, "") or ""))

print("== method ต่างกันบน path เดียวกัน -> ผ่าน (คนละ endpoint) ==")
MAIN_POST = MAIN_DUP.replace("@app.get(", "@app.post(")
check("same path, different method -> ALLOWED",
      not (fo._python_write_guard(os.path.join(src, "main.py"), MAIN_POST, "") or ""))

print("== เขียนทับไฟล์ตัวเอง (router เดิม) -> ต้องไม่ฟ้องตัวเอง ==")
err_self = fo._python_write_guard(os.path.join(src, "routers", "loyalty.py"),
                                  ROUTER + "\n\n@router.get('/{user_id}/tier')\ndef tier(user_id: int):\n    return {}\n",
                                  ROUTER) or ""
check("a file is not compared against itself", "already registers" not in err_self)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
