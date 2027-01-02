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

print("== ONODE-12: a save with DIFFERENT detached content is a different call ==")
g3 = RepeatedCallGuard()
head = "x" * 400                       # the part a 300-char cut used to keep
for i in range(3):
    args_i = {"filename": "ONODE-12.csv", "content": head + f"row-set {i}"}
    g3.record("save_test_design", args_i, f"CSV Validation Failed ({i + 3} error(s))")
fixed = {"filename": "ONODE-12.csv", "content": head + "row-set fixed"}
check("a 4th save with new content (differing after 300 chars) is NOT skipped",
      not g3.would_repeat("save_test_design", fixed))
same = {"filename": "ONODE-12.csv", "content": head + "row-set 2"}
g3.record("save_test_design", same, "CSV Validation Failed (5 error(s))")
g3.record("save_test_design", same, "CSV Validation Failed (5 error(s))")
check("the SAME content sent again and again is skipped",
      g3.would_repeat("save_test_design", same))
msg = g3.skip_message("save_test_design", same)
check("the skip message is never empty and repeats the last answer",
      "NOT RUN" in msg and "5 error(s)" in msg)
import core.guard_hooks as gh2  # noqa: E402
from types import SimpleNamespace  # noqa: E402
ctx = SimpleNamespace(action="save_test_design", args=same, state={"guard": g3.to_state()})
blocked = gh2.repeat_call_before(ctx)
check("the guard hook's Block carries that message (Athena saw four blank results)",
      blocked is not None and "5 error(s)" in blocked.message)

# OLY-67 (ONODE-110, 1 Jan 2027): each run_command was the last one plus one more identical clause,
# each answered one more "null" — never identical, never caught, 25 steps gone
g4 = RepeatedCallGuard(limit=3)
clause = "console.log(JSON.stringify(l.packages['node_modules/x/node_modules/js-yaml']||null))"
def _grow(n):
    return {"command": 'node -e "const l=require(\'./mobile/package-lock.json\'); '
            + "; ".join([clause] * n) + '"'}
for n in (2, 3, 4):
    g4.record("run_command", _grow(n), "[SUCCESS] Command Success:\n" + "\n".join(["null"] * n))
check("a command that only grows by repeating its own clause is the same call, skipped at the limit",
      g4.would_repeat("run_command", _grow(5)))
check("a command with a DIFFERENT clause is not", not g4.would_repeat(
    "run_command", {"command": 'node -e "const l=require(\'./mobile/package-lock.json\'); console.log(l.name)"'}))

print("== a write forgets the reads and runs before it (DECO-86, 2 Jan 2027) ==")
from core import guard_hooks as gh  # noqa: E402


class _Ctx:
    def __init__(self, action, args, result=None, state=None):
        self.action, self.args, self.result, self.state = action, args, result, state if state is not None else {}


st = {}
probe = {"command": "node tests/_probe.mjs"}
for _ in range(3):
    gh.repeat_call_after(_Ctx("run_command", probe, {"success": True, "output": "[SUCCESS] old text"}, st))
check("three identical runs -> the fourth would be skipped", gh.repeat_call_before(_Ctx("run_command", probe, state=st)) is not None)
gh.repeat_call_after(_Ctx("write_file", {"file_path": "tests/_probe.mjs", "content": "new"},
                          {"success": True, "output": "[SUCCESS] File Written"}, st))
check("after the probe file is rewritten the same command runs again",
      gh.repeat_call_before(_Ctx("run_command", probe, state=st)) is None)
st2 = {}
for _ in range(3):
    gh.repeat_call_after(_Ctx("run_command", probe, {"success": True, "output": "[SUCCESS] old text"}, st2))
gh.repeat_call_after(_Ctx("write_file", {"file_path": "x", "content": "y"},
                          {"success": False, "output": "[ERROR] refused"}, st2))
check("a REFUSED write changes nothing: the run is still skipped",
      gh.repeat_call_before(_Ctx("run_command", probe, state=st2)) is not None)
st3 = {}
w = {"file_path": "a.txt", "content": "same"}
for _ in range(3):
    gh.repeat_call_after(_Ctx("write_file", w, {"success": True, "output": "[SUCCESS] File Written"}, st3))
check("the same write sent again and again is still a repeat",
      gh.repeat_call_before(_Ctx("write_file", w, state=st3)) is not None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
