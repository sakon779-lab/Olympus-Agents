# -*- coding: utf-8 -*-
"""SCRUM-57: จำแนก infra-fail vs เทสตกจริง — ผิดทางไหนก็อันตราย

หลัก: infra-fail (env ตายก่อนถึงตัวเทส) ห้ามเป็น latest verdict — แต่ regression แดงยกกระดานจริง
ก็ห้ามโดนซ่อนใต้ธง infra (แดงทั้งกระดานคือ verdict ที่ต้องเห็น ไม่ใช่ noise)
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.sync_test_results import _classify_infra_failure

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def rows(n_fail, dur, err, n_pass=0):
    out = [{"status": "FAIL", "duration_s": dur, "error_message": err} for _ in range(n_fail)]
    out += [{"status": "PASS", "duration_s": 5.0, "error_message": None} for _ in range(n_pass)]
    return out


print("== ไม่ใช่ infra เมื่อยังมีเทสผ่าน ==")
infra, _ = _classify_infra_failure(31, 30, rows(1, 5.0, "assert failed", n_pass=30))
check("1 fail among passes -> not infra", not infra)
infra, _ = _classify_infra_failure(0, 0, [])
check("empty run -> not infra", not infra)

print("== jenkins-19 shape: ตายเร็วยกชุด = infra ==")
infra, reason = _classify_infra_failure(31, 0, rows(31, 0.01, "ConnectionError: Connection refused"))
check("0/31 fast deaths -> INFRA", infra)
check("reason mentions the evidence", "died before" in (reason or "") or "connection-class" in (reason or ""))

print("== ตายช้าแต่ error เป็นภาษา 'ต่อไม่ติด' = infra ==")
infra, _ = _classify_infra_failure(10, 0, rows(10, 8.0, "HTTPConnectionPool: Max retries exceeded with url"))
check("slow but connection-class errors -> INFRA", infra)
infra, _ = _classify_infra_failure(10, 0,
                                   rows(5, 8.0, "502 Bad Gateway") + rows(5, 8.0, "assert 40 == 80"))
check("half connection-class errors -> INFRA (majority rule)", infra)

print("== เคสอันตราย: แดงยกกระดานจริง ต้องไม่โดนซ่อน ==")
infra, reason = _classify_infra_failure(31, 0, rows(31, 6.5, "AssertionError: expected 'CONFIRMED' but got 'SOFT_LOCKED'"))
check("real all-red regression -> NOT infra (stays the latest verdict)", not infra)
check("...with a reason explaining why it was kept", "real test verdicts" in (reason or ""))
infra, _ = _classify_infra_failure(31, 0, rows(2, 7.0, "Connection refused") + rows(29, 7.0, "assert x"))
check("minority connection errors among real fails -> NOT infra", not infra)

print("== fast-death alone is enough (บาง infra ตายเงียบไม่มีข้อความ) ==")
infra, _ = _classify_infra_failure(5, 0, rows(5, 0.2, None))
check("0 passed + subsecond deaths + no messages -> INFRA", infra)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
