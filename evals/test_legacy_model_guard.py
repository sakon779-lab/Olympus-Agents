# -*- coding: utf-8 -*-
"""SCRUM-37 impossible box: legacy monolith (models ฝังใน main.py) ต้องแก้ไขได้และย้ายออกได้

หลัก: guard C ปัดเฉพาะ model ที่ 'การเขียนครั้งนี้' invent — model เก่าที่อยู่มาก่อนผ่านได้
(additive rule ยังกันการลบอยู่); และ move_functions ย้าย CLASS ได้ (ทางออกเดียวของ legacy model)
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

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# workspace ปลอมตามโครงที่ file_ops คาด (BASE/{PROJECT}_{AGENT}/src)
base = tempfile.mkdtemp(prefix="legacy_guard_")
orig_base = settings.BASE_WORKSPACE_DIR
settings.BASE_WORKSPACE_DIR = base
ws = settings.AGENT_WORKSPACE
os.makedirs(os.path.join(ws, "src"))

LEGACY_MAIN = '''from fastapi import FastAPI
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"


app = FastAPI()
'''
with open(os.path.join(ws, "src", "main.py"), "w", encoding="utf-8") as f:
    f.write(LEGACY_MAIN)

import core.tools.file_ops as fo

print("== additive write ลง legacy main.py (model เก่ายังอยู่) ต้องผ่าน ==")
new_main = LEGACY_MAIN + "\nfrom src.routers import loyalty\napp.include_router(loyalty.router)\n"
os.makedirs(os.path.join(ws, "src", "routers"))
with open(os.path.join(ws, "src", "routers", "loyalty.py"), "w", encoding="utf-8") as f:
    f.write("router = None\n")
err = fo._python_write_guard(os.path.join(ws, "src", "main.py"), new_main, LEGACY_MAIN)
check("append import to legacy monolith -> ALLOWED", not err)

print("== model ที่ invent ใหม่นอก models.py ยังโดนปัด ==")
invented = LEGACY_MAIN + "\n\nclass Coupon(Base):\n    __tablename__ = 'coupons'\n"
err = fo._python_write_guard(os.path.join(ws, "src", "main.py"), invented, LEGACY_MAIN)
check("newly invented model -> REJECTED", err and "Coupon" in err)
check("...and the reject names the relocation door", err and "move_functions" in err)
check("...but does not blame the legacy User", err and "'User'" not in err)

print("== move_functions ย้าย CLASS ออกจาก monolith ได้ ==")
out = fo.move_functions("src/main.py", "src/models.py", "User")
check("class move succeeds", out.startswith("✅"), )
moved_models = open(os.path.join(ws, "src", "models.py"), encoding="utf-8").read()
main_after = open(os.path.join(ws, "src", "main.py"), encoding="utf-8").read()
check("User now lives in models.py", "class User(Base):" in moved_models)
check("...and left main.py", "class User" not in main_after)

print("== ชื่อที่ไม่มีจริง -> error บอกทั้ง functions และ classes ==")
out = fo.move_functions("src/main.py", "src/models.py", "Ghost")
check("missing name error mentions class(es)", "class(es)" in out)

settings.BASE_WORKSPACE_DIR = orig_base

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
