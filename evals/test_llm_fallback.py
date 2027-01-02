# -*- coding: utf-8 -*-
"""A spent quota falls back to the agent's second model (no network: the provider call is stubbed).

ONODE-53 (9 Nov 2026): Iris ran on Gemini's free tier (20 requests/day/model); the daily cap came back
as a 429, the retry wrapper sent the same request into it three times and the chain paused for a day.

    python evals/test_llm_fallback.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAILURES.append(name)


import core.llm_client as lc  # noqa: E402

GEMINI_DAY = ("Error: Server returned 429 - {'error': {'code': 429, 'message': 'You exceeded your current quota. "
              "Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, "
              "limit: 20, model: gemini-3.6-flash. Please retry in 19h53m12.5s.', 'status': 'RESOURCE_EXHAUSTED'}}")

print("== 1. what a spent quota looks like ==")
check("Gemini's daily cap → its own retry delay", abs(lc.quota_spent(GEMINI_DAY) - (19 * 3600 + 53 * 60 + 12.5)) < 1,
      lc.quota_spent(GEMINI_DAY))
check("a per-minute 429 with a delay in seconds", lc.quota_spent("Error: Server returned 429 - retry in 41s") == 41)
check("DeepSeek's 402 balance → an hour", lc.quota_spent("Error: Server returned 402 - Insufficient Balance") == 3600)
check("a bare 429 with no word on how long → a minute", lc.quota_spent("Error: Server returned 429 - slow down") == 60)
check("a 500, a timeout, a reply → not a quota", not any(lc.quota_spent(t) for t in (
    "Error: Server returned 500 - boom", "Error: Timeout (openai took too long)", '{"action": "x"} 429 times')))

GEM_503 = ("Error: Server returned 503 - Error code: 503 - [{'error': {'code': 503, 'message': 'This model is "
           "currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', "
           "'status': 'UNAVAILABLE'}}]")
check("Gemini's 503 'high demand' (DECO-86) → a short stay on the fallback", lc.overloaded(GEM_503) == lc.OVERLOADED_S)
check("…and it is NOT a spent quota (chain_pause never waits on it)", lc.quota_spent(GEM_503) == 0)
check("a plain 500, a reply mentioning 503 → not overloaded", not any(lc.overloaded(t) for t in (
    "Error: Server returned 500 - boom", '{"action": "x", "note": "503 high demand"}')))

print("\n== 2. the switch ==")
calls = []


def fake_impl(messages, _cfg=None, **kw):
    m = (_cfg or {}).get("model") or "gemini-3.6-flash"
    calls.append((m, (_cfg or {}).get("base_url")))
    return GEMINI_DAY if m == "gemini-3.6-flash" else '{"action": "task_complete"}'


lc._query_qwen_impl = fake_impl
import core.history_recorder as _hr  # noqa: E402
_hr.record_call = lambda *a, **k: None   # an eval writes no logs/history files
for k in list(os.environ):
    if k.startswith("TESTFB_"):
        del os.environ[k]
os.environ["TESTFB_MODEL"] = "gemini-3.6-flash"
os.environ["TESTFB_BASE_URL"] = "https://generativelanguage.googleapis.com/v1beta/openai/"
lc._SPENT.clear()

r = lc.query_qwen([{"role": "user", "content": "hi"}], agent="TestFB")
check("no fallback declared → the quota error comes back as before", r == GEMINI_DAY and len(calls) == 1, calls)

os.environ["TESTFB_FALLBACK_MODEL"] = "deepseek-v4-flash"
os.environ["TESTFB_FALLBACK_BASE_URL"] = "https://api.deepseek.com/v1"
calls.clear()
r = lc.query_qwen([{"role": "user", "content": "hi"}], agent="TestFB")
check("declared → the same call is answered by the fallback", r.startswith('{"action"')
      and [c[0] for c in calls] == ["gemini-3.6-flash", "deepseek-v4-flash"]
      and calls[1][1] == "https://api.deepseek.com/v1", calls)
calls.clear()
lc.query_qwen([{"role": "user", "content": "again"}], agent="TestFB")
check("…and the next call goes straight to it (the spent model is not asked again)",
      [c[0] for c in calls] == ["deepseek-v4-flash"], calls)
fb = lc.fallback_config("TestFB")
check("the fallback key defaults to the global LLM_API_KEY", fb["api_key"] == lc.settings.LLM_API_KEY)

lc._SPENT[("TestFB", "gemini-3.6-flash")] = time.time() - 1
calls.clear()
lc.query_qwen([{"role": "user", "content": "later"}], agent="TestFB")
check("once the provider's delay has passed the primary is tried again", calls[0][0] == "gemini-3.6-flash", calls)

calls.clear()
lc.query_qwen([{"role": "user", "content": "x"}], agent="TestFB", model="gemini-3.6-flash")
check("a caller that names its own model is never re-routed", [c[0] for c in calls] == ["gemini-3.6-flash"], calls)

def busy_impl(messages, _cfg=None, **kw):
    m = (_cfg or {}).get("model") or "gemini-3.6-flash"
    calls.append((m, (_cfg or {}).get("base_url")))
    return GEM_503 if m == "gemini-3.6-flash" else '{"action": "task_complete"}'


lc._query_qwen_impl = busy_impl
lc._SPENT.clear()
calls.clear()
r = lc.query_qwen([{"role": "user", "content": "busy"}], agent="TestFB")
check("a 503 'high demand' re-sends the same call to the fallback",
      [c[0] for c in calls] == ["gemini-3.6-flash", "deepseek-v4-flash"] and "task_complete" in r, calls)
stay = lc._SPENT.get(("TestFB", "gemini-3.6-flash"), 0) - time.time()
check("…and stays there for minutes, not a day", 0 < stay <= lc.OVERLOADED_S + 1, stay)
lc._query_qwen_impl = fake_impl

print("\n== 3. the provider's words survive the LangChain client ==")
from core.llm_langchain import _err_text  # noqa: E402


class _E(Exception):
    message = "Error code: 429"
    body = [{"error": {"message": "Quota exceeded ... Please retry in 19h53m12.5s.", "status": "RESOURCE_EXHAUSTED"}}]


t = "Error: Server returned 429 - " + _err_text(_E())
check("a list body (Gemini's streamed 429) rides along, so the retry delay is read",
      lc.quota_spent(t) > 19 * 3600, t)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ llm fallback checks passed")
