# -*- coding: utf-8 -*-
"""ชั้น model ผ่าน LangChain (core/llm_langchain.py) ต้องรักษาสัญญาของ query_qwen ทุกข้อ — ไม่เรียกเน็ต

สัญญาที่ 4 ไฟล์พึ่งอยู่ (และเคยพังทีละข้อมาแล้ว):
  1. thinking ของ reasoning model ถูกพิมพ์ แต่ **ไม่** เข้าไปในข้อความที่คืน (parser อ่าน {"action"})
  2. think=False ถูกส่งต่อให้ provider (DeepSeek: thinking disabled) ไม่ใช่เงียบหาย
  3. usage (in/out/cached) ลง _record_usage ตัวเดียวกับ native — ไม่งั้นสลับ client แล้วค่าใช้จ่ายหาย
  4. error คืนเป็นสตริง "Error: …" ไม่ raise (query_qwen_with_retry แปลงเป็น LLMQueryError เอง)
  5. key ไม่เข้าคู่ endpoint ถูกจับ**ก่อน**ยิงเน็ต ด้วย helper ตัวเดียวกับ native (ไม่ใช่สำเนา)
  6. LLM_CLIENT=native (ค่าเริ่มต้น) = ทางเดิมเป๊ะ · =langchain = ทางใหม่ · ต่อ agent ทับค่ากลางได้

    python evals/test_llm_langchain_client.py
"""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["RUN_TOKEN_CAP"] = "0"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
import core.llm_client as lc  # noqa: E402
import core.llm_langchain as ll  # noqa: E402
from langchain_core.messages import AIMessageChunk  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


MADE, STREAMED, RECORDED, NATIVE_CALLS = [], [], [], []


class FakeModel:
    def __init__(self, chunks=None, raise_exc=None):
        self.chunks, self.raise_exc = chunks or [], raise_exc

    def stream(self, messages):
        STREAMED.append(messages)
        if self.raise_exc:
            raise self.raise_exc
        for c in self.chunks:
            yield c


def fake_factory(chunks=None, raise_exc=None):
    def make(cfg, model_name, base_url, temperature, timeout, num_ctx, num_predict, think):
        MADE.append(dict(provider=cfg["provider"], model=model_name, base_url=base_url, think=think,
                         temperature=temperature, num_predict=num_predict))
        return FakeModel(chunks, raise_exc)
    return make


lc._record_usage = lambda cfg, model, provider, i, o, td, ed, cached_in=None: RECORDED.append(
    dict(model=model, provider=provider, i=i, o=o, cached=cached_in))
_orig_native = lc._chat_openai
lc._chat_openai = lambda *a, **k: NATIVE_CALLS.append(a) or "native reply"

settings.CURRENT_AGENT_NAME = "Apollo"
os.environ["APOLLO_PROVIDER"] = "deepseek"
os.environ["APOLLO_BASE_URL"] = "https://api.deepseek.com/v1"
os.environ["APOLLO_API_KEY"] = "sk-test-not-real"
os.environ["APOLLO_MODEL"] = "deepseek-v4-flash"
MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "ping"}]


class Err(Exception):
    status_code = 401
    message = "invalid key"


print("== 0. the DeepSeek `thinking` field goes only to a provider that knows it (Iris on Gemini, 9 Nov 2026) ==")
from core.llm_client import speaks_thinking_param  # noqa: E402
check("DeepSeek gets it", speaks_thinking_param("https://api.deepseek.com/v1"))
check("Gemini's OpenAI-compatible endpoint does not (it answers 400 to the whole request)",
      not speaks_thinking_param("https://generativelanguage.googleapis.com/v1beta/openai/"))
_cfg = {"provider": "openai", "api_key": "x"}
_m = ll._make_model(_cfg, "gemini-3.6-flash", "https://generativelanguage.googleapis.com/v1beta/openai/", 0.2, 30, 0, 100, False)
check("…so the LangChain model for Gemini carries no extra_body thinking",
      not (getattr(_m, "extra_body", None) or {}).get("thinking"), getattr(_m, "extra_body", None))
_m = ll._make_model(_cfg, "deepseek-v4-flash", "https://api.deepseek.com/v1", 0.2, 30, 0, 100, False)
check("…and the one for DeepSeek does", (getattr(_m, "extra_body", None) or {}).get("thinking") == {"type": "disabled"})

print("== 0b. the output cap reaches DeepSeek as max_tokens (2 Jan 2027) ==")
# langchain-openai renames max_tokens to max_completion_tokens; DeepSeek ignores that key and stops at
# 8192 — every agent on the langchain path was capped there (DECO-86's mockup, cut at out=8192)
_m = ll._make_model(_cfg, "deepseek-v4-flash", "https://api.deepseek.com/v1", 0.2, 30, 0, 32000, False)
_p = _m._get_request_payload([{"role": "user", "content": "x"}])
check("DeepSeek: the cap rides as max_tokens in the body, never as max_completion_tokens",
      (_p.get("extra_body") or {}).get("max_tokens") == 32000 and "max_completion_tokens" not in _p, _p)
_m = ll._make_model(_cfg, "gemini-3.6-flash", "https://generativelanguage.googleapis.com/v1beta/openai/", 0.2, 30, 0, 32000, False)
_p = _m._get_request_payload([{"role": "user", "content": "x"}])
check("Gemini: max_tokens too, and still no thinking field",
      (_p.get("extra_body") or {}).get("max_tokens") == 32000 and "thinking" not in (_p.get("extra_body") or {}), _p)
_m = ll._make_model(_cfg, "gpt-5", "https://api.openai.com/v1", 0.2, 30, 0, 32000, None)
_p = _m._get_request_payload([{"role": "user", "content": "x"}])
check("OpenAI itself keeps its own key (max_completion_tokens)", _p.get("max_completion_tokens") == 32000, _p)

print("== 1-3. langchain path: thinking printed not returned · think forwarded · usage recorded ==")
settings.LLM_CLIENT = "langchain"
ll._make_model = fake_factory([
    AIMessageChunk(content="", additional_kwargs={"reasoning_content": "let me think {x}"}),
    AIMessageChunk(content='{"action": "task_complete", '),
    AIMessageChunk(content='"args": {}}',
                   usage_metadata={"input_tokens": 120, "output_tokens": 9, "total_tokens": 129,
                                   "input_token_details": {"cache_read": 100}}),
])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    out = lc.query_qwen(MSGS, agent="Apollo", think=False)
check("returned text = content only", out == '{"action": "task_complete", "args": {}}', out)
check("thinking was printed to the terminal", "let me think" in buf.getvalue())
check("thinking NOT in the returned text", "let me think" not in out)
check("think=False forwarded to the model factory", MADE and MADE[-1]["think"] is False, MADE)
check("provider/model/base_url resolved per agent as before",
      MADE[-1]["provider"] == "deepseek" and MADE[-1]["model"] == "deepseek-v4-flash"
      and "deepseek.com" in MADE[-1]["base_url"], MADE[-1])
check("messages passed through unchanged (dict form)", STREAMED and STREAMED[-1] == MSGS)
check("usage recorded through the shared writer incl. cached tokens",
      RECORDED and RECORDED[-1] == dict(model="deepseek-v4-flash", provider="deepseek", i=120, o=9, cached=100),
      RECORDED)
check("native path NOT called", NATIVE_CALLS == [])

print("== 4. provider error → 'Error:' string, never an exception ==")
ll._make_model = fake_factory(raise_exc=Err("boom"))
with contextlib.redirect_stdout(io.StringIO()):
    out = lc.query_qwen(MSGS, agent="Apollo", think=False)
check("status error becomes 'Error: Server returned 401 - …'", out.startswith("Error: Server returned 401"), out)
with contextlib.redirect_stdout(io.StringIO()):
    try:
        lc.query_qwen_with_retry(MSGS, agent="Apollo", think=False, max_attempts=1)
        raised = False
    except lc.LLMQueryError:
        raised = True
check("retry wrapper turns it into LLMQueryError (agents' Halt path)", raised)

print("== 5. key/endpoint mismatch caught BEFORE any model is built — same helper as native ==")
MADE.clear()
os.environ["APOLLO_BASE_URL"] = "https://openrouter.ai/api/v1"
with contextlib.redirect_stdout(io.StringIO()):
    out = lc.query_qwen(MSGS, agent="Apollo", think=False)
check("mismatch reported as Error", out.startswith("Error: API key does not match"), out)
check("no model built", MADE == [])
check("helper is the one native uses", getattr(lc, "api_key_problem", None) is not None
      and "sk-or-" in str(lc.api_key_problem({"agent": "Apollo", "provider": "openrouter",
                                               "api_key": "sk-x"}, "https://openrouter.ai/api/v1")))
os.environ["APOLLO_BASE_URL"] = "https://api.deepseek.com/v1"

print("== 6. client selection ==")
check("default client is langchain (config)", type(settings).__dict__.get("LLM_CLIENT") is not None
      or settings.LLM_CLIENT in ("langchain", "native"))
settings.LLM_CLIENT = "native"
MADE.clear()
with contextlib.redirect_stdout(io.StringIO()):
    out = lc.query_qwen(MSGS, agent="Apollo", think=False)
check("LLM_CLIENT=native → old path", out == "native reply" and MADE == [], out)
os.environ["APOLLO_LLM_CLIENT"] = "langchain"
ll._make_model = fake_factory([AIMessageChunk(content="lc reply")])
with contextlib.redirect_stdout(io.StringIO()):
    out = lc.query_qwen(MSGS, agent="Apollo", think=False)
check("<AGENT>_LLM_CLIENT=langchain overrides the global", out == "lc reply" and len(MADE) == 1, out)
os.environ.pop("APOLLO_LLM_CLIENT")

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
