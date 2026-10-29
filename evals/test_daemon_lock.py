# -*- coding: utf-8 -*-
"""daemon pid-lock — กัน merge watcher/kb sync รันซ้อน (สองตัวซ้อน = อาจ deploy ซ้ำ)"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.daemon_lock as dl

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


import tempfile

dl._LOCK_DIR = tempfile.mkdtemp(prefix="daemon_lock_eval_")  # อย่าแตะ lock จริงของ daemon ที่รันอยู่

print("== วงจรปกติ: จอง → holder เห็น → จองซ้ำไม่ได้ → คืน ==")
check("first acquire wins", dl.acquire("evald"))
check("holder = our pid", dl.holder("evald") == os.getpid())
check("second acquire refused while held", not dl.acquire("evald"))
dl.release("evald")
check("released -> holder None", dl.holder("evald") is None)
check("re-acquire after release", dl.acquire("evald"))
dl.release("evald")

print("== stale lock (process ตายไม่ทัน release) ต้องไม่ขวางการ start รอบหน้า ==")
with open(dl._path("evald"), "w", encoding="utf-8") as f:
    f.write("999999999")  # pid ที่ไม่มีจริง
check("dead pid -> holder None (stale cleaned)", dl.holder("evald") is None)
check("...and the lock file was removed", not os.path.exists(dl._path("evald")))
check("acquire succeeds over the stale lock", dl.acquire("evald"))
dl.release("evald")

print("== release ของคนอื่นห้ามลบ ==")
with open(dl._path("evald"), "w", encoding="utf-8") as f:
    f.write(str(os.getpid() + 1))
dl.release("evald")  # ไม่ใช่ pid เรา
check("someone else's lock survives our release", os.path.exists(dl._path("evald")))
os.remove(dl._path("evald"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
