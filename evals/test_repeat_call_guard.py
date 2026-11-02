# -*- coding: utf-8 -*-
"""SCRUM-64: เรียก tool เดิมได้คำตอบเดิมซ้ำๆ = รอบกำลังย่ำอยู่กับที่

เคสจริง (SCRUM-37, 25 ส.ค.): Athena เรียก git_pull 14 ครั้งจาก 25 step ได้ข้อความเดิมทุกครั้ง —
ข้อความนั้นบอกเองว่า "This is NORMAL and is not an error to retry. Carry on with the actual work."
คำแนะนำที่อยู่ในผลลัพธ์หยุดโมเดลที่ไม่ได้อ่านผลลัพธ์ไม่ได้ ต้องเป็นกลไก
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["A2A_CHOREOGRAPHY"] = "off"
from core.config import settings
settings.CURRENT_AGENT_NAME = "Apollo"

from core.progress import RepeatedCallGuard

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


PULL = ("[SUCCESS] Nothing to pull: branch 'feature/SCRUM-37-Athena-qa_a33853e6' does not exist "
        "on origin yet — it is local-only until your first push. This is NORMAL and is not an "
        "error to retry. Carry on with the actual work.")

print("== call เดิม + ผลเดิม -> เตือนเมื่อถึงเพดาน ==")
g = RepeatedCallGuard()
check("first call is silent", g.record("git_pull", {}, PULL) == "")
check("second call is silent", g.record("git_pull", {}, PULL) == "")
msg = g.record("git_pull", {}, PULL)
check("third identical call -> directive", msg.startswith("🔁 STOP REPEATING"))
check("...names the tool", "git_pull" in msg)
check("...tells it to move on with what it knows", "next REAL step" in msg)
check("...and offers the honest exit", "completion action" in msg)

print("== ครั้งถัดไปควรถูกข้ามไม่ต้องรันจริง ==")
check("would_repeat is true after the cap", g.would_repeat("git_pull", {}))
check("a DIFFERENT tool is unaffected", not g.would_repeat("list_files", {}))
check("same tool, different args is unaffected",
      not g.would_repeat("git_pull", {"branch": "other"}))

print("== ผลลัพธ์ที่เปลี่ยนไป = คืบหน้า ไม่ใช่การย่ำ ==")
g2 = RepeatedCallGuard()
g2.record("run_command", {"cmd": "pytest"}, "2 failed")
g2.record("run_command", {"cmd": "pytest"}, "1 failed")
check("changing results never trip the guard",
      g2.record("run_command", {"cmd": "pytest"}, "0 failed") == "")

print("== ทนต่อความต่างเล็กน้อยท้ายข้อความ (log ยาวๆ) ==")
g3 = RepeatedCallGuard()
long_a = PULL + " " + "x" * 500
long_b = PULL + " " + "y" * 500          # ต่างกันเฉพาะส่วนที่เกิน 200 ตัวแรก
g3.record("git_pull", {}, long_a)
g3.record("git_pull", {}, long_b)
check("identical prefixes count as the same answer",
      g3.record("git_pull", {}, long_a).startswith("🔁"))

print("== ต่อสายเข้า Athena จริง (รันจาก role file ผ่าน core/guard_runtime ตั้งแต่ 2 พ.ย.) ==")
# เดิมด่านนี้ grep หาโค้ด inline ใน agent.py — ตอนนี้ guard ย้ายเป็น hook แล้ว จึงถามของจริง:
# role ของ Athena ประกาศมันไหม และเมื่อเรียกผ่านทางเดียวกับ loop มันข้ามคำตอบที่รู้แล้วจริงไหม
from core.roles import load_role
from core import guard_runtime as GR
check("Athena's role declares loop.repeat_call", "loop.repeat_call" in load_role("Athena").guardrails)
_ran = []
_ex = lambda a, k: _ran.append(a) or {"success": True, "output": PULL}
GR.reset()
_out = [GR.run_tool("Athena", "git_pull", {}, _ex) for _ in range(4)]
check("...attaches the directive to the 3rd identical answer", "STOP REPEATING" in _out[2]["output"])
check("...and skips the 4th call without running it", _out[3].get("blocked") and _ran.count("git_pull") == 3)

print("== ทางออกที่ซื่อสัตย์: ไม่มีอะไรให้ส่งมอบ ก็ต้องจบได้ ==")
src_a = open(os.path.join(ROOT, "agents", "athena", "agent.py"), encoding="utf-8").read()
check("Athena tracks an already-delivered refusal", "_already_delivered = True" in src_a)
check("...and may finish without a PR in that case",
      "not pr_created and _already_delivered" in src_a)
check("...only when its own summary says so (no free pass)",
      "already (been )?delivered|duplicate" in src_a)
check("...labelled so the chain sees 'nothing new', not 'success'",
      "NOTHING TO DELIVER" in src_a)
check("the normal DoD gate still demands a PR", "blocked task_complete: no successful create_pr" in src_a)

print("== chain: 'ไม่มีอะไรให้ส่งมอบ' ต้องไม่ถูกอ่านเป็นความล้มเหลวของ Athena ==")
import a2a.choreography as ch2
check("_ok() treats the informational result as fine (chain continues)",
      ch2._ok("ℹ️ NOTHING TO DELIVER — cases already delivered on main"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
