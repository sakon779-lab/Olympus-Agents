# -*- coding: utf-8 -*-
"""สลับโหมด gate 3 จากหน้า monitor — เขียน .env ต้องแม่นและไม่ทำลายบรรทัดอื่น

โหมดนี้คือสวิตช์แรงที่สุดบนหน้า (auto = Themis merge เอง) การเขียน .env พลาดหนึ่งบรรทัด
= config ทั้งระบบเพี้ยน จึงแยกตรรกะเป็นฟังก์ชันบริสุทธิ์แล้วเทสก่อนแตะไฟล์จริง
"""
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")

from run_engine import GATE3_MODES, set_gate3_mode_text

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


ENV = (
    "# comment about gates\n"
    "THEMIS_TIMEOUT=600\n"
    "THEMIS_GATE3_MODE=auto\n"
    "# THEMIS_GATE3_MODE=off   <- old note, must stay a comment\n"
    "OTHER=1\n"
)

print("== เปลี่ยนค่าบรรทัดจริง ไม่แตะบรรทัดอื่น ==")
out = set_gate3_mode_text(ENV, "advisory")
check("mode changed", "THEMIS_GATE3_MODE=advisory" in out)
check("old value gone", "THEMIS_GATE3_MODE=auto" not in out.replace("# THEMIS_GATE3_MODE=off", ""))
check("commented line untouched", "# THEMIS_GATE3_MODE=off   <- old note, must stay a comment" in out)
check("neighbours untouched", "THEMIS_TIMEOUT=600" in out and "OTHER=1" in out)
check("line count unchanged", len(out.splitlines()) == len(ENV.splitlines()))
check("trailing newline preserved", out.endswith("\n"))

print("== ไม่มีบรรทัดนั้นมาก่อน -> ต่อท้ายให้ ==")
out = set_gate3_mode_text("A=1\nB=2\n", "blocking")
check("appended", out.splitlines()[-1] == "THEMIS_GATE3_MODE=blocking")
check("existing lines kept", out.startswith("A=1\nB=2\n"))

print("== ทุกโหมดที่รองรับเขียนได้ ==")
check("all four modes round-trip",
      all(f"THEMIS_GATE3_MODE={m}" in set_gate3_mode_text(ENV, m) for m in GATE3_MODES))
check("the four modes are the documented ones",
      set(GATE3_MODES) == {"off", "advisory", "blocking", "auto"})

print("== หน้า monitor มีปุ่มและถามยืนยันก่อนเข้า auto ==")
html = open(r"D:\Project\Olympus-Agents\a2a\monitor.html", encoding="utf-8").read()
check("chip has a change link", "cycleGate3(" in html)
check("cycles through all four", "GATE3_ORDER=['off','advisory','blocking','auto']" in html)
check("asks before switching to auto", "next==='auto'&&!confirm(" in html)
check("posts to the engine endpoint", "/config/gate3" in html)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
