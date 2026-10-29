# -*- coding: utf-8 -*-
"""SCRUM-64: ชื่อที่ถูกนิยามแล้ว ห้ามถูก 'แอบเขียนทับ' ในบล็อก if/try ระดับโมดูล

เคสจริง (SCRUM-37 รอบ 8): main.py ลงเอยด้วย engine สามตัว — top-level หนึ่ง, ในบล็อก if อีกสอง
guard เดิมนับเฉพาะ top-level ตรงๆ จึงมองไม่เห็น แล้วปล่อยผ่านจน gate 3 ต้องมาจับปลายทาง
แต่ try/except import ทางเลือก (ujson→json) ต้องไม่โดนจับผิด — คนละ branch = ทำงานอันเดียว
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


tmp = tempfile.mkdtemp(prefix="rebind_")

path = os.path.join(tmp, "main.py")


def guard(src, old=""):
    """old="" = ไฟล์ใหม่ — กันไม่ให้ additive rule (คนละข้อ) มาบังผลของ guard ที่กำลังทดสอบ"""
    return fo._python_write_guard(path, src, old) or ""


print("== เคส SCRUM-37: base + conditional override -> REJECT ==")
bad = '''from sqlalchemy import create_engine

URL = "sqlite:///:memory:"
engine = create_engine(URL)

if URL.startswith("sqlite"):
    engine = create_engine(URL, poolclass=None)
'''
err = guard(bad)
check("conditional rebind of a top-level name -> REJECTED", "MORE THAN ONCE" in err)
check("...names the offender", "'engine'" in err or "engine" in err)
check("...and teaches the one-assignment shape", "assigns the name exactly once" in err)

print("== if/else ที่ assign ชื่อเดียวครั้งเดียว (ทางที่ถูก) -> ผ่าน ==")
good = '''from sqlalchemy import create_engine

URL = "sqlite:///:memory:"
if URL.startswith("sqlite"):
    engine = create_engine(URL, poolclass=None)
else:
    engine = create_engine(URL)
'''
check("single conditional assignment -> ALLOWED", not guard(good))

print("== try/except import ทางเลือก -> ต้องไม่โดนจับผิด ==")
alt = '''try:
    import ujson as json
except ImportError:
    import json

VALUE = 1
'''
check("alternative imports in one try -> ALLOWED", not guard(alt))

print("== if TYPE_CHECKING: import (ครั้งเดียว) -> ผ่าน ==")
tc = '''from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.models import User

VALUE = 2
'''
check("TYPE_CHECKING import -> ALLOWED", not guard(tc))

print("== สอง if แยกกันที่เขียนชื่อเดียวกัน -> REJECT (ทั้งคู่รันได้) ==")
two_ifs = '''import os

if os.getenv("A"):
    handler = 1

if os.getenv("B"):
    handler = 2
'''
check("two separate ifs binding one name -> REJECTED", "MORE THAN ONCE" in guard(two_ifs))

print("== ของเดิมยังทำงาน: top-level ซ้ำสองครั้ง -> REJECT ==")
plain = "router = 1\nrouter = 2\n"
check("plain duplicate still rejected", "MORE THAN ONCE" in guard(plain))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
