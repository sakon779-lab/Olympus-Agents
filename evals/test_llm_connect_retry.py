# -*- coding: utf-8 -*-
"""A connection that broke before the request was sent is asked again; one that broke after is not.

12 Dec 2026: api.deepseek.com reset 3 of 5 TLS handshakes (curl exit 35) and every live agent run
halted on OpenAIConnectionError — nothing under the agent's own three tries asked again, and
core.network_fix retries a reset for requests GETs only. A failure before the request left this
machine costs nothing to repeat; one after it may have been billed, so it is never re-sent here.

  §1 classification, measured on REAL sockets: a local server that resets the TLS handshake and
     one that reads the request and then resets — for requests AND httpx
  §2 LangChain streamed path (the default client): handshake resets are retried and the reply
     arrives; a reset after a chunk arrived, or a read error, is reported, never re-sent
  §3 LangChain native tool-calling path: same rule
  §4 native requests path (_chat_openai): the real handshake exception is retried, the real
     after-send exception is not
  §5 LLM_CONNECT_RETRIES=0 turns it off; the tries are bounded
  §6 the root cause that day: DeepSeek's IPv6 handshakes failed 11/15 while IPv4 went 15/15, and
     the openai SDK's httpx (its own fork, httpx2) was not covered by network_fix's IPv4 preference
     — ChatOpenAI now gets an IPv4-only client; proven against an IPv6-only local server

    python evals/test_llm_connect_retry.py
"""
import contextlib
import io
import os
import socket
import struct
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["RUN_TOKEN_CAP"] = "0"

import core.network_fix  # noqa: F401,E402
import httpx  # noqa: E402
import openai  # noqa: E402
import requests  # noqa: E402
from core.config import settings  # noqa: E402
import core.llm_client as lc  # noqa: E402
import core.llm_langchain as ll  # noqa: E402
from langchain_core.messages import AIMessage, AIMessageChunk  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


def resetting_server(after_read):
    """Accepts and resets the connection (RST, SO_LINGER 0) — at once (the client is in its TLS
    handshake) or after reading the request (it was sent)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(16)

    def run():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            if after_read:
                try:
                    c.recv(65536)
                except OSError:
                    pass
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            c.close()
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


HS = resetting_server(False)
AR = resetting_server(True)
HS_URL, AR_URL = f"https://127.0.0.1:{HS}/v1/chat/completions", f"http://127.0.0.1:{AR}/v1/chat/completions"


def caught(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return e
    return None


def as_openai(real):
    """The openai SDK's wrapping of an httpx failure, exactly as it raises it (`from err`)."""
    try:
        raise openai.APIConnectionError(request=httpx.Request("POST", HS_URL)) from real
    except openai.APIConnectionError as e:
        return e


print("== 1. classification on real sockets ==")
rq_hs = caught(lambda: requests.post(HS_URL, json={"a": 1}, timeout=5, stream=True))
rq_ar = caught(lambda: requests.post(AR_URL, json={"a": 1}, timeout=5, stream=True))
hx_hs = caught(lambda: httpx.post(HS_URL, json={"a": 1}, timeout=5))
hx_ar = caught(lambda: httpx.post(AR_URL, json={"a": 1}, timeout=5))
check("requests: handshake reset = never sent", rq_hs is not None and lc.never_sent(rq_hs), repr(rq_hs))
check("requests: reset after the request was read = sent", rq_ar is not None and not lc.never_sent(rq_ar), repr(rq_ar))
check("requests: both are the same exception type (only the place differs)",
      type(rq_hs) is type(rq_ar), (type(rq_hs), type(rq_ar)))
check("httpx: handshake reset = never sent", hx_hs is not None and lc.never_sent(hx_hs), repr(hx_hs))
check("httpx: reset after send = sent", hx_ar is not None and not lc.never_sent(hx_ar), repr(hx_ar))
import importlib  # noqa: E402
_sdk_pkg = importlib.import_module(openai.DefaultHttpxClient.__mro__[1].__module__.split(".")[0])
with _sdk_pkg.Client() as _c:                   # the httpx the openai SDK really uses (httpx2 in 3.x)
    sdk_hs = caught(lambda: _c.post(HS_URL, json={"a": 1}, timeout=5))
    sdk_ar = caught(lambda: _c.post(AR_URL, json={"a": 1}, timeout=5))
check(f"the SDK's own {_sdk_pkg.__name__}: handshake reset = never sent",
      sdk_hs is not None and lc.never_sent(sdk_hs), repr(sdk_hs))
check(f"the SDK's own {_sdk_pkg.__name__}: reset after send = sent",
      sdk_ar is not None and not lc.never_sent(sdk_ar), repr(sdk_ar))
check("openai.APIConnectionError over a handshake reset = never sent", lc.never_sent(as_openai(hx_hs)))
check("openai.APIConnectionError over the SDK's handshake reset = never sent", lc.never_sent(as_openai(sdk_hs)))
check("openai.APIConnectionError over a read reset = sent", not lc.never_sent(as_openai(hx_ar)))
_s = socket.socket()                    # a port nobody listens on
_s.bind(("127.0.0.1", 0))
closed = _s.getsockname()[1]
_s.close()
rq_refused = caught(lambda: requests.post(f"http://127.0.0.1:{closed}/x", json={}, timeout=5))
hx_refused = caught(lambda: httpx.post(f"http://127.0.0.1:{closed}/x", json={}, timeout=5))
check("connection refused = never sent (requests, httpx)",
      lc.never_sent(rq_refused) and lc.never_sent(hx_refused), (repr(rq_refused), repr(hx_refused)))
check("a plain error is not a connect failure", not lc.never_sent(ValueError("x")))

settings.LLM_CONNECT_RETRIES = 3
settings.LLM_CONNECT_RETRY_DELAY_S = 0
CFG = {"provider": "deepseek", "agent": "Apollo", "api_key": "sk-test", "model": "m"}
MSGS = [{"role": "user", "content": "hi"}]
lc._record_usage = lambda *a, **k: None

print("== 2. LangChain streamed path ==")


class Flaky:
    """stream()/bind_tools().invoke() that fail with `excs` in turn, then answer."""

    def __init__(self, excs, chunks=None, fail_after_chunk=None):
        self.excs, self.calls = list(excs), 0
        self.chunks = chunks or [AIMessageChunk(content="answered")]
        self.fail_after_chunk = fail_after_chunk

    def stream(self, messages):
        self.calls += 1
        if self.excs:
            raise self.excs.pop(0)
        for c in self.chunks:
            yield c
            if self.fail_after_chunk is not None:
                raise self.fail_after_chunk

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls += 1
        if self.excs:
            raise self.excs.pop(0)
        return AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a"}, "id": "1"}])


def run_chat(model, tools=None):
    ll._make_model = lambda *a, **k: model
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = ll.chat(MSGS, CFG, "m", "https://api.deepseek.com/v1", 0.2, 30, 0, 100, False, tools=tools)
    return out, buf.getvalue()


m = Flaky([as_openai(hx_hs), as_openai(hx_hs)])
out, printed = run_chat(m)
check("two handshake resets, then the reply arrives", out == "answered" and m.calls == 3, (out, m.calls))
check("each retry is said out loud", printed.count("asking again") == 2, printed[:300])
m = Flaky([as_openai(hx_ar)])
out, _ = run_chat(m)
check("a reset after send is reported, not re-sent", out.startswith("Error:") and m.calls == 1, (out, m.calls))
m = Flaky([], chunks=[AIMessageChunk(content="half")], fail_after_chunk=as_openai(hx_hs))
out, _ = run_chat(m)
check("a failure after a chunk arrived is never re-sent (even if it looks like a connect error)",
      out.startswith("Error:") and m.calls == 1, (out, m.calls))
m = Flaky([as_openai(hx_hs)] * 4)
out, _ = run_chat(m)
check("bounded: 1 + LLM_CONNECT_RETRIES tries, then the error string", out.startswith("Error:") and m.calls == 4,
      (out, m.calls))

print("== 3. LangChain native tool-calling path ==")
TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}}}]
m = Flaky([as_openai(hx_hs)])
out, _ = run_chat(m, tools=TOOLS)
check("handshake reset, then the tool call arrives", '"read_file"' in out and m.calls == 2, (out, m.calls))
m = Flaky([as_openai(hx_ar)])
out, _ = run_chat(m, tools=TOOLS)
check("read reset is reported once", out.startswith("Error:") and m.calls == 1, (out, m.calls))

print("== 4. native requests path ==")


class FakeResp:
    status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self):
        yield b'data: {"choices":[{"delta":{"content":"native ok"}}]}'
        yield b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2}}'
        yield b"data: [DONE]"


def fake_post(fail_url, n):
    calls = []

    def post(url, **kw):
        calls.append(url)
        if len(calls) <= n:
            return requests.post(fail_url, **kw)    # the real failure, from a real socket
        return FakeResp()
    return post, calls


real_post = lc._SESSION.post
try:
    lc._SESSION.post, calls = fake_post(HS_URL, 2)
    with contextlib.redirect_stdout(io.StringIO()):
        out = lc._chat_openai(MSGS, CFG, "m", "https://api.deepseek.com/v1", 0.2, 5, 100, False)
    check("two real handshake resets, then the reply", out == "native ok" and len(calls) == 3, (out, len(calls)))
    lc._SESSION.post, calls = fake_post(AR_URL, 1)
    e = caught(lambda: lc._chat_openai(MSGS, CFG, "m", "https://api.deepseek.com/v1", 0.2, 5, 100, False))
    check("a real after-send reset is raised to the caller (its 'Error:' string), not re-sent",
          e is not None and len(calls) == 1, (repr(e), len(calls)))

    print("== 5. off switch ==")
    settings.LLM_CONNECT_RETRIES = 0
    lc._SESSION.post, calls = fake_post(HS_URL, 1)
    e = caught(lambda: lc._chat_openai(MSGS, CFG, "m", "https://api.deepseek.com/v1", 0.2, 5, 100, False))
    check("LLM_CONNECT_RETRIES=0: no retry", e is not None and len(calls) == 1, (repr(e), len(calls)))
    m = Flaky([as_openai(hx_hs)])
    out, _ = run_chat(m)
    check("LLM_CONNECT_RETRIES=0 on LangChain too", out.startswith("Error:") and m.calls == 1, (out, m.calls))
finally:
    lc._SESSION.post = real_post
settings.LLM_CONNECT_RETRIES = 3

print("== 6. the LangChain path connects over IPv4 only (as network_fix makes requests do) ==")
ll = importlib.reload(ll)                      # §2-§5 replaced _make_model with fakes
client = ll._ipv4_client()
m = ll._make_model(CFG, "deepseek-v4-flash", "https://api.deepseek.com/v1", 0.2, 30, 0, 100, False)
check("ChatOpenAI is given the shared IPv4 client", getattr(m, "http_client", None) is client and client is not None)


def tiny_http(family, host):
    s = socket.socket(family)
    s.bind((host, 0))
    s.listen(4)

    def run():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            c.close()
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


v4 = tiny_http(socket.AF_INET, "127.0.0.1")
check("it reaches an IPv4 server", client.get(f"http://127.0.0.1:{v4}/").text == "ok")
if socket.has_ipv6:
    try:
        v6 = tiny_http(socket.AF_INET6, "::1")
    except OSError:
        v6 = None
    if v6:
        check("a plain httpx client reaches the IPv6-only server (the test can tell)",
              httpx.get(f"http://[::1]:{v6}/").text == "ok")
        e = caught(lambda: client.get(f"http://[::1]:{v6}/"))
        check("the IPv4 client cannot open an IPv6 socket at all", e is not None and lc.never_sent(e), repr(e))
settings.LLM_IPV4 = False
ll._IPV4_CLIENT = None
m = ll._make_model(CFG, "deepseek-v4-flash", "https://api.deepseek.com/v1", 0.2, 30, 0, 100, False)
check("LLM_IPV4=0 leaves httpx to pick", getattr(m, "http_client", None) is None)
settings.LLM_IPV4 = True

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
