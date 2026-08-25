# -*- coding: utf-8 -*-
"""SCRUM-64: เรียก tool เดิมได้คำตอบเดิมซ้ำๆ = รอบกำลังย่ำอยู่กับที่

เคสจริง (SCRUM-37, 25 ส.ค.): Athena เรียก git_pull 14 ครั้งจาก 25 step ได้ข้อความเดิมทุกครั้ง —
ข้อความนั้นบอกเองว่า "This is NORMAL and is not an error to retry. Carry on with the actual work."
คำแนะนำที่อยู่ในผลลัพธ์หยุดโมเดลที่ไม่ได้อ่านผลลัพธ์ไม่ได้ ต้องเป็นกลไก
"""
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")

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

print("== ต่อสายเข้า Athena จริง ==")
src = open(r"D:\Project\Olympus-Agents\agents\athena\agent.py", encoding="utf-8").read()
check("Athena builds a guard per round", "repeat_guard = RepeatedCallGuard()" in src)
check("...skips a call whose answer is known", "repeat_guard.would_repeat(action, args)" in src)
check("...and attaches the directive to the tool output", "repeat_note" in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
