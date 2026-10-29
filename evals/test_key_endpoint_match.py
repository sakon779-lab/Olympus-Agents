# -*- coding: utf-8 -*-
"""key ต้องเข้าคู่กับ endpoint — จับก่อนยิง ไม่ใช่รอ 401 สามครั้งแล้ว chain ตาย

เคสจริง (25 ส.ค.): สลับ Prometheus จาก OpenRouter กลับ DeepSeek โดยแก้ BASE_URL/MODEL
แต่ลืม PROMETHEUS_API_KEY (sk-or-…) ⇒ ยิง DeepSeek ด้วย key ผิดเจ้า, 401 x3, full chain
18 นาทีตายโดย log ชี้ไปที่ Prometheus ทั้งที่ต้นเหตุอยู่ใน .env
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Prometheus"

import core.llm_client as lc

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


CALLED = []


def _blow_up(*a, **kw):
    CALLED.append(a)
    raise AssertionError("network must not be touched when the key is obviously wrong")


def cfg(key, agent="Prometheus"):
    return {"provider": "openai", "api_key": key, "agent": agent}


orig_post = lc._SESSION.post
try:
    lc._SESSION.post = _blow_up

    print("== key ผิดเจ้า -> error ที่บอกวิธีแก้ ไม่ยิงเน็ต ==")
    out = lc._chat_openai([], cfg("sk-or-v1-abc"), "deepseek-reasoner",
                          "https://api.deepseek.com/v1", 0.0, 60, 100, False)
    check("deepseek + openrouter key -> refused before the request",
          isinstance(out, str) and out.startswith("Error: API key does not match"))
    check("...names the offending env var", "PROMETHEUS_API_KEY" in out)
    check("...explains the pairing rule", "commented out together" in out)
    check("...and nothing was sent", CALLED == [])

    out = lc._chat_openai([], cfg("sk-594dabc"), "stealth/ox-alpha",
                          "https://openrouter.ai/api/v1", 0.0, 60, 100, False)
    check("openrouter + non-openrouter key -> refused", out.startswith("Error: API key does not match"))
    check("...says what an OpenRouter key looks like", "sk-or-" in out)

    print("== ไม่มี key เลย -> ข้อความเดิม (ไม่กลืนเคสนี้) ==")
    out = lc._chat_openai([], cfg(""), "m", "https://api.deepseek.com/v1", 0.0, 60, 100, False)
    check("missing key keeps its own message", "needs an API key" in out)

    print("== คู่ที่ถูกต้อง -> ผ่านด่านนี้ไปยิงจริง ==")
    for key, url in (("sk-or-v1-abc", "https://openrouter.ai/api/v1"),
                     ("sk-594dabc", "https://api.deepseek.com/v1"),
                     ("anything", "https://some-other-host/v1")):
        CALLED.clear()
        try:
            lc._chat_openai([], cfg(key), "m", url, 0.0, 60, 100, False)
        except AssertionError:
            pass  # ยิงจริง = ผ่านด่านนี้แล้ว ซึ่งคือสิ่งที่ต้องการ
        check(f"{url.split('//')[1][:22]:<22} + matching key -> proceeds", CALLED != [])
finally:
    lc._SESSION.post = orig_post

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
