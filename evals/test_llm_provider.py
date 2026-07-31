# -*- coding: utf-8 -*-
"""Prove the openai-compatible path end-to-end against a fake DeepSeek, without spending money.

Checks the things that actually break a provider port:
  1. SSE framing is parsed (not Ollama's one-JSON-per-line)
  2. reasoning_content is NOT returned to the agent loop (it would poison the action parser)
  3. usage lands in agent_token_usage with provider + cached_input_tokens
  4. a missing API key fails loudly instead of silently 401-ing mid-chain
  5. the Ollama path still behaves exactly as before
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, r"D:\Project\Olympus-Agents")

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

print("=== 3. ollama path unchanged (config resolves to ollama) ===")
os.environ["LLM_PROVIDER"] = "ollama"
settings.LLM_PROVIDER = "ollama"
cfg = settings.get_llm_config("Hephaestus")
print("provider=%s base_url=%s model=%s" % (cfg["provider"], cfg["base_url"], cfg["model"]))
assert cfg["provider"] == "ollama"
assert cfg["base_url"].startswith("http")
print("PASS")
srv.shutdown()
