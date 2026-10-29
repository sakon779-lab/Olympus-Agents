# -*- coding: utf-8 -*-
"""SCRUM-61: run token cap — agent ที่วนต้องโดนตัดที่ต้นทาง LLM ไม่ใช่รอตาคน

หลัก: เกิน cap = query_qwen คืน error string ทันทีโดยไม่แตะโมเดล/network; ใต้ cap หรือปิด cap
หรือไม่มี run_id = ผ่านไปตามปกติ; อ่านยอดไม่ได้ = fail-open (0)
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

import core.llm_client as lc
import core.token_usage as tu
from core.agent_context import set_run_id

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


class PastGuard(Exception):
    """โยนจาก get_llm_config ที่ patch ไว้ — พิสูจน์ว่า call ผ่าน guard ไปถึงขั้น resolve config"""


orig_cfg = settings.__class__.get_llm_config
orig_sum = tu.run_total_tokens
orig_cap = settings.RUN_TOKEN_CAP


def cfg_raiser(self, agent=None):
    raise PastGuard()


MSG = [{"role": "user", "content": "hi"}]

try:
    settings.__class__.get_llm_config = cfg_raiser

    print("== เกิน cap -> ปฏิเสธทันที ไม่แตะ network ==")
    settings.RUN_TOKEN_CAP = 1000
    tu.run_total_tokens = lambda rid: 5_000_000
    set_run_id("evalrun1")
    out = lc.query_qwen(MSG)
    check("refused with an error string", isinstance(out, str) and out.startswith("Error: RUN TOKEN CAP"))
    check("error names the spend and the knob", "5,000,000" in out and "RUN_TOKEN_CAP" in out)

    print("== ใต้ cap -> ผ่าน guard ==")
    tu.run_total_tokens = lambda rid: 500
    try:
        lc.query_qwen(MSG)
        check("call proceeded past the guard", False)
    except PastGuard:
        check("call proceeded past the guard", True)

    print("== cap ปิด (0) -> ไม่เช็คเลย ==")
    settings.RUN_TOKEN_CAP = 0
    tu.run_total_tokens = lambda rid: 999_999_999_999
    try:
        lc.query_qwen(MSG)
        check("cap off -> proceeds", False)
    except PastGuard:
        check("cap off -> proceeds", True)

    print("== ไม่มี run_id (งาน ad-hoc) -> ไม่เช็ค ==")
    settings.RUN_TOKEN_CAP = 1000
    set_run_id(None)
    tu.run_total_tokens = lambda rid: 999_999_999_999
    try:
        lc.query_qwen(MSG)
        check("no run_id -> proceeds", False)
    except PastGuard:
        check("no run_id -> proceeds", True)

    print("== fail-open: อ่านยอดไม่ได้ = 0 = ไม่บล็อก ==")
    set_run_id("evalrun2")

    def broken(rid):
        raise RuntimeError("db down")

    # run_total_tokens ตัวจริงกลืน exception เอง — เช็คตัวจริงกับ DB ปลอมพัง
    tu.run_total_tokens = orig_sum
    import core.token_usage as tu2
    orig_connect = tu2._connect
    tu2._connect = broken
    try:
        check("real run_total_tokens fails open to 0", orig_sum("evalrun2") == 0)
        try:
            lc.query_qwen(MSG)
            check("unreadable spend -> proceeds", False)
        except PastGuard:
            check("unreadable spend -> proceeds", True)
    finally:
        tu2._connect = orig_connect
finally:
    settings.__class__.get_llm_config = orig_cfg
    tu.run_total_tokens = orig_sum
    settings.RUN_TOKEN_CAP = orig_cap
    set_run_id(None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
