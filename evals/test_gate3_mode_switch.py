# -*- coding: utf-8 -*-
"""สลับโหมด gate 3 จากหน้า monitor — เขียน .env ต้องแม่นและไม่ทำลายบรรทัดอื่น

โหมดนี้คือสวิตช์แรงที่สุดบนหน้า (auto = Themis merge เอง) การเขียน .env พลาดหนึ่งบรรทัด
= config ทั้งระบบเพี้ยน จึงแยกตรรกะเป็นฟังก์ชันบริสุทธิ์แล้วเทสก่อนแตะไฟล์จริง
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
html = open(os.path.join(ROOT, "a2a", "monitor.html"), encoding="utf-8").read()
check("chip has a change link", "cycleGate3(" in html)
check("cycles through all four", "GATE3_ORDER=['off','advisory','blocking','auto']" in html)
check("asks before switching to auto", "next==='auto'&&!confirm(" in html)
check("posts to the engine endpoint", "/config/gate3" in html)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")


# ── โหมดต่อโปรเจกต์ (21 ต.ค. 2026) ────────────────────────────────────────────
# SOB2 สงวนปุ่ม merge ไว้กับเซสชันของตัวเอง `auto` จึงใช้กับมันไม่ได้เลย ส่วน PLRS ไม่มีเงื่อนไขนั้น
# ค่าเดียวทั้งระบบจึงบังคับให้ต้องเลือกระหว่าง "ปล่อย SOB2 หลวม" กับ "เปลี่ยน PLRS ทั้งที่ไม่มีใครขอ"
print("\n== gate3 โหมดต่อโปรเจกต์ ==")
import os as _os  # noqa: E402
from core.config import settings as _st  # noqa: E402

_saved = {k: _os.environ.get(k) for k in
          ("THEMIS_GATE3_MODE", "THEMIS_SOB2_GATE3_MODE", "THEMIS_PLRS_GATE3_MODE")}
try:
    _os.environ["THEMIS_SOB2_GATE3_MODE"] = "blocking"
    _os.environ.pop("THEMIS_PLRS_GATE3_MODE", None)

    check("prefix ที่ตั้งค่าเฉพาะ ใช้ค่าของตัวเอง",
          _st.gate3_mode_for("SOB2-29") == "blocking")
    check("prefix ที่ไม่ได้ตั้ง ตกไปใช้ค่ารวม เหมือนเดิมทุกประการ",
          _st.gate3_mode_for("PLRS-97") == _st.THEMIS_GATE3_MODE)
    check("ไม่มี issue key ก็ยังได้ค่ารวม ไม่ใช่ error",
          _st.gate3_mode_for("") == _st.THEMIS_GATE3_MODE)
    check("คีย์ที่ไม่มีขีดกลาง ไม่ถูกตีความเป็น prefix",
          _st.gate3_mode_for("SOB2") == _st.THEMIS_GATE3_MODE)

    _os.environ["THEMIS_SOB2_GATE3_MODE"] = "bolcking"   # พิมพ์ผิด
    check("ค่าที่ไม่รู้จักถือว่าไม่ได้ตั้ง — ตกไปใช้ค่ารวม ไม่ใช่ปิดด่านเงียบๆ",
          _st.gate3_mode_for("SOB2-29") == _st.THEMIS_GATE3_MODE)

    _os.environ["THEMIS_SOB2_GATE3_MODE"] = "BLOCKING"
    check("ตัวพิมพ์ใหญ่ก็ใช้ได้",
          _st.gate3_mode_for("sob2-29") == "blocking")
finally:
    for _k, _v in _saved.items():
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v
