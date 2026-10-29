# -*- coding: utf-8 -*-
"""SCRUM-64: หัก loop 'ตอบซ้ำข้ามเทิร์น' — วงจรปิดที่ทำให้ SCRUM-37 ตายสองรอบก่อนถึง PR

หลัก: ไม่มี action ⇒ ไม่มี tool result ใหม่ + hint เดิม ⇒ input เท่าเดิม ⇒ ตอบเดิม
ทางแก้ต้องเปลี่ยน "ของที่ส่งเข้าไป" ไม่ใช่ย้ำกฎเดิม: detector จับซ้ำ + prune rejection ซ้ำ
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hephaestus"

from core.parser import repeats_previous

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# ย่อหน้าจริงจาก SCRUM-37 รอบ 6 (ตัดมา) — ยาวพอที่ detector จะสนใจ
PARA = ("Actually, looking at the test setup more carefully - the conftest.py sets DATABASE_URL "
        "to sqlite memory before importing src.main. The current engine create_engine call will "
        "create an in-memory SQLite engine without StaticPool. But since conftest sets the env var "
        "before import, and the app's engine is the one used, I need to fix the engine creation.")

print("== คำตอบเดิมซ้ำข้ามเทิร์น -> จับได้ ==")
check("identical reply -> repeat", repeats_previous(PARA, PARA))
check("same content, different whitespace/case -> repeat",
      repeats_previous(PARA.upper().replace(" ", "\n  "), PARA))
check("mostly-same reply (one sentence added) -> repeat",
      repeats_previous(PARA + " Let me try append_file instead.", PARA))

print("== คำตอบที่คืบหน้าจริง -> ต้องไม่ถูกจับผิด ==")
other = ("The guard rejected the write because models.py already maps that table. I will read "
         "src/models.py first to see which class owns it, then import that class in the router "
         "instead of defining a new one, and finally append the endpoint to the router module.")
check("different reasoning -> not a repeat", not repeats_previous(other, PARA))
check("short replies are never flagged", not repeats_previous("ok", "ok"))
check("empty previous (first turn) -> not a repeat", not repeats_previous(PARA, ""))

print("== prune: rejection ซ้ำถูกตัด เหลือตัวล่าสุด ==")
from agents.hephaestus.agent import _drop_duplicate_rejections

REJ = ("❌ REJECTED — src/main.py imports module(s) that do NOT exist: ['src.routers.loyalty'].\n"
       "The file was NOT changed.")
OTHER_REJ = "❌ REJECTED — this write would DELETE existing code from src/main.py: ..."
history = [
    {"role": "system", "content": "prompt"},
    {"role": "user", "content": "task"},
    {"role": "assistant", "content": "a1"},
    {"role": "user", "content": REJ},
    {"role": "assistant", "content": "a2"},
    {"role": "user", "content": REJ},          # สำเนา
    {"role": "assistant", "content": "a3"},
    {"role": "user", "content": OTHER_REJ},    # กำแพงคนละอัน — ต้องอยู่
    {"role": "assistant", "content": "a4"},
    {"role": "user", "content": REJ},          # ตัวล่าสุดของ REJ — ต้องอยู่
]
before = len(history)
removed = _drop_duplicate_rejections(history)
check("two stale copies removed", removed == 2 and len(history) == before - 2)
rejections = [m["content"] for m in history if m["role"] == "user" and "REJECTED" in m["content"]]
check("latest copy of the repeated wall survives", REJ in rejections)
check("only one copy of it left", rejections.count(REJ) == 1)
check("a DIFFERENT rejection is untouched", OTHER_REJ in rejections)
check("assistant turns and task are untouched",
      [m["content"] for m in history if m["role"] == "assistant"] == ["a1", "a2", "a3", "a4"])
check("order preserved (latest rejection stays last)", history[-1]["content"] == REJ)

print("== ไม่มีอะไรซ้ำ -> ไม่แตะ history ==")
clean = [{"role": "user", "content": REJ}, {"role": "assistant", "content": "x"}]
check("nothing to prune -> 0 removed", _drop_duplicate_rejections(clean) == 0 and len(clean) == 2)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
