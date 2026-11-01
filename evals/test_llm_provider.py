# -*- coding: utf-8 -*-
"""Prove the openai-compatible path end-to-end against a fake DeepSeek, without spending money.

Checks the things that actually break a provider port:
  1. SSE framing is parsed (not Ollama's one-JSON-per-line)
  2. reasoning_content is NOT returned to the agent loop (it would poison the action parser)
  3. usage lands in agent_token_usage with provider + cached_input_tokens
  4. a missing API key fails loudly instead of silently 401-ing mid-chain
  5. the Ollama path still behaves exactly as before
"""
import os
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CHUNKS = [
    {"choices": [{"delta": {"reasoning_content": "let me think... {\"action\": \"trap\"}"}}]},
    {"choices": [{"delta": {"content": "{\"action\": "}}]},
    {"choices": [{"delta": {"content": "\"task_complete\"}"}}]},
    {"choices": [], "usage": {"prompt_tokens": 12345, "completion_tokens": 42,
                              "prompt_cache_hit_tokens": 11000}},
]
SEEN = {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN["auth"] = self.headers.get("Authorization")
        SEEN["payload"] = body
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for c in CHUNKS:
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.02)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 8791), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

import os  # noqa: E402
# ด่านนี้ตรวจ transport แบบ requests ของ core/llm_client.py โดยเฉพาะ (SSE framing, header, payload)
# ทาง LangChain (ค่าเริ่มต้นตั้งแต่ 1 พ.ย. 2026) มีด่านของตัวเอง: evals/test_llm_langchain_client.py
os.environ["LLM_CLIENT"] = "native"
os.environ["LLM_PROVIDER"] = "openai"
os.environ["LLM_API_KEY"] = "sk-test-key"
os.environ["TESTAGENT_BASE_URL"] = "http://127.0.0.1:8791/v1"
os.environ["TESTAGENT_MODEL"] = "deepseek-reasoner"

from core.config import settings  # noqa: E402
from core import llm_client  # noqa: E402

recorded = {}
llm_client._record_usage = lambda cfg, m, p, i, o, td, ed, cached_in=None: recorded.update(
    dict(agent=cfg["agent"], model=m, provider=p, inp=i, out=o, cached=cached_in, eval_s=ed))

print("=== 1. openai-compatible path ===")
out = llm_client.query_qwen([{"role": "user", "content": "hi"}], agent="TestAgent")
print("returned  :", repr(out))
print("auth hdr  :", SEEN["auth"])
print("payload   : stream=%s include_usage=%s max_tokens=%s no_keep_alive=%s no_num_ctx=%s" % (
    SEEN["payload"].get("stream"),
    (SEEN["payload"].get("stream_options") or {}).get("include_usage"),
    SEEN["payload"].get("max_tokens"),
    "keep_alive" not in SEEN["payload"],
    "options" not in SEEN["payload"]))
print("recorded  :", recorded)

assert out == '{"action": "task_complete"}', "content must exclude reasoning"
assert "trap" not in out, "reasoning_content leaked into the agent-visible reply!"
assert SEEN["auth"] == "Bearer sk-test-key"
assert (SEEN["payload"].get("stream_options") or {}).get("include_usage") is True
assert "keep_alive" not in SEEN["payload"] and "options" not in SEEN["payload"]
assert recorded["provider"] == "openai" and recorded["inp"] == 12345
assert recorded["out"] == 42 and recorded["cached"] == 11000
assert recorded["eval_s"] > 0, "throughput timing must be measured client-side"
print("PASS\n")

print("=== 2. missing API key fails loudly ===")
os.environ["LLM_API_KEY"] = ""
settings.LLM_API_KEY = ""
err = llm_client.query_qwen([{"role": "user", "content": "hi"}], agent="TestAgent")
print("returned  :", err[:90])
assert err.startswith("Error:") and "API key" in err
print("PASS\n")

print("=== 3. ollama path unchanged (an agent with no override follows the global) ===")
# เดิมข้อนี้ถาม config ของ Hephaestus ซึ่ง .env ตั้ง HEPHAESTUS_PROVIDER=openai ทับไว้
# ⇒ eval แดงมาตั้งแต่ย้ายทุก agent ไป DeepSeek ทั้งที่เส้นทาง ollama ไม่ได้พังเลย
# มันทดสอบ "ค่า global ยังเป็น ollama อยู่มั้ย" ซึ่งไม่ใช่สิ่งที่หัวข้อนี้ตั้งใจจะคุ้ม
# ใช้ agent สมมติที่ไม่มี <AGENT>_PROVIDER / _MODEL / _BASE_URL ใน .env แทน — ทดสอบ
# ตัวเส้นทางเอง และไม่พังอีกเมื่อค่า global เปลี่ยนในอนาคต (22 ต.ค. 2026)
os.environ["LLM_PROVIDER"] = "ollama"
settings.LLM_PROVIDER = "ollama"
cfg = settings.get_llm_config("ZZNoOverrideAgent")
print("provider=%s base_url=%s model=%s" % (cfg["provider"], cfg["base_url"], cfg["model"]))
assert cfg["provider"] == "ollama"
assert cfg["base_url"].startswith("http")

# และยืนยันว่า override ต่อ agent ยังชนะ global จริง — เป็นกลไกที่ทำให้ข้อบนเคยแดง
cfg_h = settings.get_llm_config("Hephaestus")
assert cfg_h["provider"] == "openai", f"คาดว่า Hephaestus ถูก .env ทับเป็น openai ได้ {cfg_h['provider']}"
print("   per-agent override ยังชนะ global: Hephaestus -> %s" % cfg_h["provider"])
print("PASS")
srv.shutdown()

print("\n=== 4. provider กับ base_url ที่เป็นคนละโลกกัน ต้องเตือน ===")
# เจอตอนซ่อมข้อ 3: config คืน provider='ollama' + base_url=api.deepseek.com ได้ และ eval ก็ผ่าน
# เพราะมันเช็คแค่ base_url.startswith('http') — ของพังอยู่ตรงนั้นโดยไม่มีใครเห็น
import logging as _lg  # noqa: E402
from core.config import _WARNED_PROVIDER_URL  # noqa: E402


class _Catch(_lg.Handler):
    def __init__(self):
        super().__init__(); self.msgs = []

    def emit(self, r):
        self.msgs.append(r.getMessage())


_h = _Catch(); _h.setLevel(_lg.WARNING)
_log = _lg.getLogger("Config"); _log.addHandler(_h)
try:
    _WARNED_PROVIDER_URL.clear()
    os.environ["LLM_PROVIDER"] = "ollama"
    settings.LLM_PROVIDER = "ollama"
    settings.get_llm_config("ZZMismatchAgent")
    assert any("provider='ollama'" in m for m in _h.msgs), "ollama + hosted URL ต้องเตือน"
    print("   ollama + api.deepseek.com -> เตือนแล้ว")

    n = len(_h.msgs)
    settings.get_llm_config("ZZMismatchAgent")
    assert len(_h.msgs) == n, "คู่เดิมต้องเตือนครั้งเดียว ไม่สแปมทุก LLM call"
    print("   คู่เดิมไม่เตือนซ้ำ")

    _WARNED_PROVIDER_URL.clear()
    _h.msgs.clear()
    os.environ["LLM_PROVIDER"] = "openai"
    settings.LLM_PROVIDER = "openai"
    settings.get_llm_config("Apollo")
    assert not _h.msgs, f"คู่ที่เข้ากันต้องเงียบ ได้: {_h.msgs}"
    print("   openai + api.deepseek.com -> เงียบถูกต้อง")
finally:
    _log.removeHandler(_h)
    _WARNED_PROVIDER_URL.clear()
print("PASS")
