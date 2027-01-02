import requests
import json
import os
import time
import logging
import socket
import core.network_fix
from core.network_fix import make_session
from core.config import settings
import sys

# ห้าม reconfigure ใน MCP server — ตัว stdout คือท่อ JSON-RPC ที่ transport ถืออยู่ในอีกเธรด
# การ reconfigure ระหว่างนั้นรอ lock ของ buffer ตลอดกาล = tool call แรกค้างทั้ง server
# (เจอ 2026-08-22: stderr หยุดตรง import llm_client พอดี) — server_*.py ประกาศตัวเองผ่าน env นี้
# ส่วน runner/eval ธรรมดายังได้ utf-8 เหมือนเดิม (สคริปต์ครึ่ง repo พึ่ง side effect นี้อยู่)
if not os.environ.get("OLYMPUS_MCP_SERVER"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# RunPod/Cloudflare LLM proxy sits behind a UA bot filter → browser session.
# Embeddings hit localhost (harmless to share the same session).
_SESSION = make_session(browser=True)

# ✅ Setup Logger
logger = logging.getLogger("LLM_Client")


# ── A connection that never carried the request is asked again (12 Dec 2026) ─────────────────
# api.deepseek.com reset 3 of 5 TLS handshakes that day (curl exit 35); every live agent run
# halted on OpenAIConnectionError, because nothing below the agent's own 3 tries asked again and
# core.network_fix's reset retry covers requests GETs only (a POST is never re-sent there).
# A failure BEFORE the request left this machine costs nothing to repeat; one AFTER it may have
# been billed (and a reply half-streamed), so only the first kind is retried.
# How each client tells them apart — measured against a local server that resets the handshake
# and one that resets after reading the request (evals/test_llm_connect_retry.py §1):
#   httpx (the openai SDK / LangChain path): ConnectError | ConnectTimeout = never sent;
#       after send it is ReadError / RemoteProtocolError.
#   requests: BOTH are ConnectionError(ProtocolError(ConnectionResetError)) — only where it
#       happened differs: inside ssl's do_handshake, or urllib3's _new_conn (TCP connect),
#       or a ConnectTimeout / NewConnectionError, means never sent.
#   The openai SDK (3.x) ships its own fork, httpx2/httpcore2 — same class names, other module —
#   so the httpx family is matched by package prefix, not one module name.
_NEVER_SENT_TYPES = {"urllib3.exceptions.NewConnectionError",
                     "urllib3.exceptions.ConnectTimeoutError",
                     "requests.exceptions.ConnectTimeout"}
_HTTPX_FAMILY = ("httpx", "httpcore")          # httpx, httpx2, httpcore, httpcore2
_HTTPX_NEVER_SENT = {"ConnectError", "ConnectTimeout"}
_NEVER_SENT_FRAMES = {"do_handshake", "_new_conn"}


def _exc_chain(e):
    seen = []
    while e is not None and not any(e is s for s in seen):
        seen.append(e)
        e = e.__cause__ or e.__context__
    return seen


def never_sent(e) -> bool:
    """True when the failed call's connection broke before the request was sent (TCP connect or
    TLS handshake) — the one failure that is always safe to send again."""
    for x in _exc_chain(e):
        t = type(x)
        if f"{t.__module__}.{t.__name__}" in _NEVER_SENT_TYPES:
            return True
        if t.__name__ in _HTTPX_NEVER_SENT and t.__module__.startswith(_HTTPX_FAMILY):
            return True
        tb = x.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_name in _NEVER_SENT_FRAMES:
                return True
            tb = tb.tb_next
    return False


def connect_retry_wait(e, attempt: int, cfg=None) -> float:
    """Seconds to wait before asking again after failure `e` on try `attempt` (0-based), or 0 =
    do not ask again (sent already, or LLM_CONNECT_RETRIES used up). Logs the retry."""
    tries = max(0, int(settings.LLM_CONNECT_RETRIES or 0))
    if attempt >= tries or not never_sent(e):
        return 0.0
    wait = float(settings.LLM_CONNECT_RETRY_DELAY_S or 0) * (2 ** attempt)
    who = ((cfg or {}).get("agent") or "-")
    # printed (the agent's DualLogger keeps stdout in its turn log); the logger would say it twice
    print(f"🔁 {who}: connection failed before the request was sent ({type(e).__name__}) — "
          f"asking again in {wait:g}s ({attempt + 1}/{tries})", flush=True)
    return wait or 0.001


def speaks_thinking_param(base_url) -> bool:
    """Whether the provider accepts DeepSeek's `thinking: {type: enabled|disabled}` field. An
    OpenAI-compatible endpoint that does not know it refuses the WHOLE request: Iris on Gemini
    (9 Nov 2026) got 400 on every call of the chain because her loop passes think=False, while a
    plain call without `think` worked. Unknown providers are not sent a field they may refuse."""
    u = str(base_url or "").lower()
    return "deepseek" in u

def allowed_gai_family():
    return socket.AF_INET

# langchain_ollama เคยถูก import ตรงนี้ให้ get_langchain_llm (ซึ่ง comment ทิ้งไปแล้วทั้งฟังก์ชัน)
# — ซาก import ลาก langchain→transformers→torch เข้ามาทุก process ~7-30 วินาทีฟรีๆ และเป็นตัวทำ
# tool call แรกของ MCP ค้างเมื่อ import เกิดใน worker thread ใต้ event loop (2026-08-22)
# ถ้าฟื้น get_langchain_llm ให้ import ChatOllama ภายในฟังก์ชันนั้นเอง


# def get_langchain_llm(temperature: float = 0):
#     """
#     ✅ Factory Function: สร้าง LangChain Object
#     ใช้สำหรับ SQL Agent หรือ Tool ที่ต้องการ LangChain Inteface
#     """
#     if ChatOllama is None:
#         raise ImportError("❌ Please install 'langchain-ollama' to use this feature.")
#
#     return ChatOllama(
#         base_url=settings.OLLAMA_BASE_URL,
#         model=settings.MODEL_NAME,
#         temperature=temperature,
#
#         # 🟢 ย้าย config สำคัญมาไว้ในนี้ครับ (สำคัญมาก)
#         # LangChain บางเวอร์ชันต้องการให้ใส่ใน constructor โดยตรง
#         num_ctx=32000,
#         num_predict=-1,
#         keep_alive="60m",
#         request_timeout=600.0,  # 🟢 เพิ่มตรงนี้
#         timeout=600.0,
#
#         # 🟢 ใส่ options ย้ำอีกที (LangChain บางตัวอ่านจากตรงนี้)
#         options={
#             "num_ctx": 32000,
#             "num_predict": -1,
#             "temperature": temperature
#         }
#     )

def get_text_embedding(text: str, model: str = None) -> list:
    """ฟังก์ชันกลางสำหรับแปลงข้อความเป็น Vector Embedding (รัน Local ตาม Config)"""

    # 🎯 1. ถ้าไม่ได้ระบุ Model มา ให้ใช้ค่า Default จาก Config (bge-m3)
    # fallback ตรงนี้ต้องตรงกับ config.EMBEDDING_MODEL เสมอ — ถ้าสองที่ไม่ตรงกัน
    # เครื่องที่ config โหลดไม่ขึ้นจะเงียบๆ เปลี่ยนมิติเวกเตอร์ทั้งระบบ
    target_model = model or getattr(settings, "EMBEDDING_MODEL", "bge-m3")

    try:
        # ดึง URL ของเครื่อง Local จาก Config
        local_ollama_url = getattr(settings, "OLLAMA_LOCAL_URL", "http://localhost:11434")

        # ตรวจสอบขนาดข้อความก่อนส่ง (ป้องกัน context length exceeded)
        # เพดาน 8192 chars นี้มาจากยุค nomic-embed-text แต่ตัวที่บีบจริงอยู่ต่ำกว่านั้น:
        # วัดเมื่อ 18 ก.ย. 2026 — ollama 0.33.2 ตัด input ของ /api/embed ที่ 2048 token เสมอ
        # ถึงตัวโมเดลจะประกาศ bert.context_length = 8192 ก็ตาม และแก้ไม่ได้ทั้งสามทาง:
        # options.num_ctx ต่อ request / Modelfile PARAMETER num_ctx / OLLAMA_CONTEXT_LENGTH
        # ระดับเซิร์ฟเวอร์ — ลองครบแล้ว prompt_eval_count คืน 2048 ทุกครั้ง
        # (ตรงกับ ollama issue #7741 / #9519 ที่ยังเปิดค้าง)
        # ⚠️ อย่าขยับเพดานนี้: เวกเตอร์ทุกตัวในกราฟถูกสร้างภายใต้ค่านี้ ขยับเมื่อไหร่ข้อความยาว
        # จะได้เวกเตอร์คนละแบบกับของที่เก็บไว้ ต้อง re-embed ทั้งกราฟ (tools/migrate_graph_embeddings.py)
        # อยากให้การตัดดังแทนที่จะเงียบ: ส่ง "truncate": false ไปกับ payload แล้วจะได้ 400
        # "the input length exceeds the context length" แทนเวกเตอร์ที่ขาดท้าย
        if len(text) > 8192:
            logger.warning(f"Text too long ({len(text)} chars), truncating to 8192 chars before embedding")
            text = text[:8192]

        # ใช้ Session ที่ถูก patch ด้วย network_fix
        # num_gpu=0: embedding รันบน CPU (user เคาะ 23 ส.ค.) — bge-m3 ตัวเล็ก ข้อความสั้น
        # CPU เร็วพอ แต่ถ้าอยู่บน GPU มันจะสลับกับโมเดล VL (6GB) ทุกตั๋วตอน sync รูป บนการ์ด
        # 8GB = thrash จน VLM timeout · ปรับกลับได้ทาง EMBEDDING_NUM_GPU (-1 = ollama จัดเอง)
        # via settings, never os.getenv: .env reaches a plain process only through pydantic
        # (os.getenv gave 0 → CPU embeddings everywhere outside an MCP server, 5 Nov 2026)
        embed_num_gpu = int(getattr(settings, "EMBEDDING_NUM_GPU", 99))
        embed_options = {"num_ctx": 2048}
        if embed_num_gpu >= 0:
            embed_options["num_gpu"] = embed_num_gpu
        payload = {"model": target_model, "input": text, "options": embed_options}
        # 5 Nov 2026 (user: "embeddings own the card"): ollama unloads an idle model after 5 min
        # and re-places it on whatever is free at the next call — on a card filled by rerankers
        # that was 100% CPU, 20x slower, found when Ares sat 35 CPU-minutes in one ask_apollo.
        # keep_alive=-1 keeps bge-m3 (0.85GB) resident where it was first placed: the GPU.
        if embed_num_gpu != 0:
            payload["keep_alive"] = -1
        response = _SESSION.post(f"{local_ollama_url}/api/embed", json=payload)

        if response.status_code == 200:
            embeddings = response.json().get("embeddings", [])
            if embeddings:
                vec = embeddings[0]
                want = getattr(settings, "EMBEDDING_DIMS", 1024)
                # the default path feeds the graph: a vector of another size would sit in the
                # index matching nothing (Jenkins wrote 1,332 of them with nomic until 10 Nov 2026).
                # An explicit model= (an A/B, a migration) is the caller's own business.
                if model is None and want and len(vec) != want:
                    logger.error(f"❌ Embedding refused: {target_model} gave {len(vec)} dims, the graph "
                                 f"holds {want} (EMBEDDING_MODEL / EMBEDDING_DIMS disagree with the KB)")
                    return []
                return vec
        else:
            logger.error(f"❌ Embedding API Error: Status {response.status_code} - {response.text}")

    except Exception as e:
        logger.error(f"❌ Local Embedding Error: {e}")

    return []


def _record_usage(cfg, model_name, provider, in_tokens, out_tokens,
                  total_duration, eval_duration, cached_in=None):
    """One writer for every provider, so spend stays comparable across a switch (best-effort)."""
    try:
        from core.token_usage import record
        from core.agent_context import get_run_id, get_issue_key
        record(cfg["agent"], model_name, in_tokens, out_tokens, total_duration, eval_duration,
               run_id=get_run_id(), issue_key=get_issue_key(),
               provider=provider, cached_input_tokens=cached_in)
    except Exception:
        pass


def api_key_problem(cfg, base_url) -> str:
    """'Error: …' when the key is missing or does not match the endpoint, else ''. ONE helper for
    the native and the LangChain path — a second copy of this check would drift (and this check
    exists because a key/endpoint mix-up once cost an 18-minute full chain)."""
    api_key = cfg.get("api_key") or ""
    if not api_key:
        return (f"Error: provider '{cfg['provider']}' needs an API key — set LLM_API_KEY "
                f"(or {(cfg['agent'] or 'AGENT').upper()}_API_KEY) in .env")
    _mismatch = None
    if "openrouter.ai" in base_url and not api_key.startswith("sk-or-"):
        _mismatch = "OpenRouter keys start with 'sk-or-'"
    elif "api.deepseek.com" in base_url and api_key.startswith("sk-or-"):
        _mismatch = "this is an OpenRouter key ('sk-or-…'), DeepSeek will reject it"
    if _mismatch:
        agent_env = (cfg["agent"] or "AGENT").upper()
        return (f"Error: API key does not match {base_url} — {_mismatch}. Fix "
                f"{agent_env}_API_KEY (or LLM_API_KEY) in .env; a per-agent key must be "
                f"commented out together with that agent's BASE_URL/MODEL when you switch "
                f"providers.")
    return ""


def _chat_openai(messages, cfg, model_name, base_url, temperature, timeout, num_predict,
                 think=None) -> str:
    """Stream from any OpenAI-compatible /chat/completions (DeepSeek, OpenRouter, …).

    Differences from Ollama that matter here:
    - SSE framing ('data: {json}' lines, terminated by 'data: [DONE]'), not one JSON per line.
    - Usage is NOT in the stream unless you ask: stream_options.include_usage. Without it token
      accounting silently records zeros, and the whole point of switching is to measure cost.
    - A reasoning model streams its thinking in `delta.reasoning_content`, separate from
      `delta.content`. It is printed but MUST NOT enter the returned text: the agent loop scans
      the reply for a single {"action": …} JSON, and thinking full of braces would poison it.
    - The API reports no timings, so tokens/sec is measured here (first token → last) to keep the
      throughput panels meaningful.
    - Ollama-only knobs (keep_alive, num_ctx, top_k, repeat_penalty) are not sent; the
      server owns its context window.
    - `think` IS forwarded, as DeepSeek's `thinking: {type: enabled|disabled}`. Thinking is the
      DEFAULT on v4-flash/v4-pro, and it does not always arrive in `reasoning_content` — the very
      first probe came back as "We need answer capital Thailand: Bangkok. Single word.Bangkok",
      i.e. the reasoning landed inside `content`, where the filter below cannot reach it. For the
      agents that must emit a parseable {"action": …} block that is fatal, so the existing
      per-call `think=False` (which every structured-output caller already passes) has to mean the
      same thing here as it does on Ollama. `think=None` sends nothing and leaves the provider's
      default alone.
    """
    api_url = f"{base_url.rstrip('/')}/chat/completions"
    # key ที่ไม่เข้าคู่กับ endpoint = 401 สามครั้งแล้ว chain ตายทั้งเส้น โดย log ชี้ไปที่ agent
    # ไม่ใช่ที่ .env (25 ส.ค.: สลับ Prometheus จาก OpenRouter กลับ DeepSeek แต่ลืม comment
    # PROMETHEUS_API_KEY ⇒ ยิง DeepSeek ด้วย sk-or-… เสีย full chain 18 นาที). บอกให้ชัดตรงนี้
    # ก่อนยิงเน็ต — ตรวจจาก prefix ที่แต่ละเจ้าออกให้ ไม่ใช่การเดา (helper เดียวกับ langchain)
    problem = api_key_problem(cfg, base_url)
    if problem:
        return problem
    api_key = cfg["api_key"]

    payload = {
        "model": model_name,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": temperature,
        "top_p": 0.85,
    }
    if num_predict and num_predict > 0:
        payload["max_tokens"] = num_predict
    if think is not None and speaks_thinking_param(base_url):
        payload["thinking"] = {"type": "enabled" if think else "disabled"}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    logger.info(f"📡 Connecting to {cfg['provider']} at {api_url} | agent={cfg['agent'] or '-'} | "
                f"Model: {model_name}")

    # perf_counter, not time.time(): a short call can finish inside time.time()'s ~15ms
    # resolution on Windows and report a 0s duration, which would divide-by-zero the
    # tokens/sec panels and make a hosted provider look like it did no work at all.
    started = time.perf_counter()
    first_token_at = None
    full_content = ""
    reasoning_chars = 0
    usage = {}

    attempt = 0
    while True:
        try:
            response = _SESSION.post(api_url, json=payload, headers=headers, stream=True,
                                     timeout=timeout)
            break
        except Exception as e:  # noqa: BLE001 — re-raised unless it never left this machine
            wait = connect_retry_wait(e, attempt, cfg)
            if not wait:
                raise
            time.sleep(wait)
            attempt += 1

    with response:
        if response.status_code != 200:
            error_msg = f"Error: Server returned {response.status_code} - {response.text[:400]}"
            logger.error(error_msg)
            return error_msg

        print("🤖 AI: ", end="", flush=True)
        for raw in response.iter_lines():
            if not raw:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                body = json.loads(data)
            except json.JSONDecodeError:
                continue
            # the usage-only final chunk carries no choices
            if body.get("usage"):
                usage = body["usage"]
            for choice in body.get("choices") or []:
                delta = choice.get("delta") or {}
                thinking = delta.get("reasoning_content")
                if thinking:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    reasoning_chars += len(thinking)
                    print(thinking, end="", flush=True)
                content = delta.get("content")
                if content:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    print(content, end="", flush=True)
                    full_content += content

    total_duration = time.perf_counter() - started
    eval_duration = (time.perf_counter() - first_token_at) if first_token_at else 0.0
    in_tokens = int(usage.get("prompt_tokens") or 0)
    out_tokens = int(usage.get("completion_tokens") or 0)
    # DeepSeek reports prompt_cache_hit_tokens; OpenAI nests it under prompt_tokens_details
    cached_in = usage.get("prompt_cache_hit_tokens")
    if cached_in is None:
        cached_in = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    cached_in = None if cached_in is None else int(cached_in)

    cache_note = "" if cached_in is None else f" cached_in={cached_in}"
    think_note = f" thinking={reasoning_chars}c" if reasoning_chars else ""
    logger.info(f"🏁 Done in {total_duration:.2f}s (in={in_tokens} out={out_tokens} tokens"
                f"{cache_note}{think_note})")
    _record_usage(cfg, model_name, cfg["provider"], in_tokens, out_tokens,
                  total_duration, eval_duration, cached_in=cached_in)
    print("\n")
    return full_content


# ── a spent quota falls back to the agent's second model (9 Nov 2026, ONODE-53) ──────────────
# Iris ran on Gemini's free tier (20 requests/day/model); ONODE-53's Iris round met the daily cap,
# retried three times into the same 429 and the whole chain paused for a day on a card whose design
# already existed. A quota is not a transport stumble — retrying it is waste. Now a 429/402 that
# says the quota or the balance is spent switches THIS agent to <AGENT>_FALLBACK_MODEL (+ optional
# _FALLBACK_BASE_URL / _FALLBACK_API_KEY / _FALLBACK_PROVIDER / _FALLBACK_NUM_PREDICT; unset = the
# global LLM_* values) and keeps it there until the provider's own "retry in …" passes (else 1 h
# for a daily/billing cap, 60 s for a short rate window). No fallback declared = behaviour as
# before. A caller that names its own model or base_url is never re-routed.
import re as _re

_QUOTA_RE = _re.compile(r"Server returned (?:429|402)\b|insufficient_quota|Insufficient Balance|RESOURCE_EXHAUSTED",
                        _re.I)
_LONG_RE = _re.compile(r"per ?day|PerDay|daily|insufficient|balance|billing", _re.I)
_RETRY_RE = _re.compile(r"retry in\s+(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:([\d.]+)s)?", _re.I)
_SPENT = {}     # (agent, model) -> epoch until which the primary is skipped
# OLY-59 (30 Dec 2026): the LAST spent quota each agent met, whatever the fallback did. ONODE-107's
# chain met DeepSeek's 402 "Insufficient Balance" on 29 Dec, resumed once 90 s later into the same
# 402 and stopped; nothing ever came back for it. The chain reads this to tell "the money is spent"
# (pause, record, resume when the provider answers) from a stumble a resume can cure.
_LAST_SPENT = {}  # agent -> {"ts", "until", "model", "base_url", "error"}
LONG_SPENT_S = 600   # a quota spent at least this long is not worth a resume in the same chain


def spent_since(agent: str, since: float):
    """The spent quota `agent` met at or after `since` (epoch), or None."""
    rec = _LAST_SPENT.get((agent or "").lower())
    return dict(rec) if rec and rec.get("ts", 0) >= since else None


def _note_spent(agent: str, cfg: dict, resp) -> None:
    wait = quota_spent(resp)
    if wait:
        now = time.time()
        _LAST_SPENT[(agent or "").lower()] = {"ts": now, "until": now + wait, "wait_s": wait,
                                    "model": (cfg or {}).get("model"),
                                    "base_url": (cfg or {}).get("base_url"),
                                    "error": str(resp)[:300]}


def quota_spent(resp) -> float:
    """Seconds the provider says its quota stays spent (0 = this is not a spent quota)."""
    text = str(resp or "")
    if not text.startswith("Error:") or not _QUOTA_RE.search(text):
        return 0.0
    m = _RETRY_RE.search(text)
    if m and any(m.groups()):
        h, mi, se = m.groups()
        secs = int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0)
        if secs > 0:
            return secs
    return 3600.0 if _LONG_RE.search(text) else 60.0


_OVERLOADED_RE = _re.compile(r"\b(?:503|529)\b.*(?:high demand|overloaded|UNAVAILABLE|try again later)",
                            _re.IGNORECASE | _re.DOTALL)
OVERLOADED_S = 300.0


def overloaded(resp) -> float:
    """Seconds to stay on the fallback when the provider says it is too busy to answer (503/529
    "high demand", "overloaded") — 0 for anything else. Not a spent quota (chain_pause never reads
    it): the model is fine, there is just no room on it right now. DECO-86 (2 Jan 2027): Iris's
    Gemini answered 503 "high demand" three retries running after her ui was saved, the round
    halted and the chain paused, while her DeepSeek fallback sat unused — it was wired only for 429."""
    text = str(resp or "")
    return OVERLOADED_S if text.startswith("Error:") and _OVERLOADED_RE.search(text) else 0.0


def fallback_config(agent: str = None):
    """The agent's second model as a full llm config, or None when none is declared."""
    primary = settings.get_llm_config(agent)
    name = primary["agent"]
    model = settings._agent_env(name, "FALLBACK_MODEL")
    if not model:
        return None
    from core.model_limits import context_window
    raw_np = settings._agent_env(name, "FALLBACK_NUM_PREDICT")
    try:
        num_predict = int(raw_np) if raw_np else settings.NUM_PREDICT
    except ValueError:
        num_predict = settings.NUM_PREDICT
    return dict(primary,
                model=model,
                provider=(settings._agent_env(name, "FALLBACK_PROVIDER") or settings.LLM_PROVIDER).strip().lower(),
                base_url=settings._agent_env(name, "FALLBACK_BASE_URL") or settings.LLM_BASE_URL or settings.OLLAMA_BASE_URL,
                api_key=settings._agent_env(name, "FALLBACK_API_KEY") or settings.LLM_API_KEY,
                num_predict=num_predict,
                num_ctx=context_window(model) or primary["num_ctx"])


def _cap_refusal() -> str:
    """The RUN TOKEN CAP refusal for this run, or ''. Asked FIRST in query_qwen (14 Nov 2026): the
    fallback wrapper of 9 Nov resolved the model config before the impl's check, and the cap must
    refuse before anything else is decided (evals/test_token_cap.py)."""
    cap = settings.RUN_TOKEN_CAP
    if cap > 0:
        from core.agent_context import get_run_id
        _rid = get_run_id()
        if _rid:
            from core.token_usage import run_total_tokens
            _used = run_total_tokens(_rid)
            if _used >= cap:
                logger.error(f"🛑 RUN TOKEN CAP: run {_rid} spent {_used:,} ≥ cap {cap:,} — call refused")
                return (f"Error: RUN TOKEN CAP reached — this run already spent {_used:,} tokens "
                        f"(cap {cap:,}, set RUN_TOKEN_CAP in .env). The job is halted; a human "
                        f"should check the log for a loop before rerunning.")

    return ""


def query_qwen(messages: list, agent: str = None, temperature: float = None, model: str = None,
               timeout: int = None, think: bool = None, base_url: str = None,
               num_ctx: int = None, num_predict: int = None, tools: list = None) -> str:
    """ห่อ _query_qwen_impl ไว้ชั้นเดียวเพื่อบันทึกบทสนทนาเต็มลง JSONL

    ที่เดียวที่บันทึก จึงครอบทุก provider ทุก agent และ **ทุกเส้น return รวมเส้นที่
    คืน "Error: ..."** ซึ่งสำคัญเพราะข้อความ error คือสิ่งที่ loop เห็นจริง · ตัว impl
    มี 5 เส้น return แล้วเส้นที่หกจะไม่ตามถ้าไปแทรกตามจุด ดู [[feedback-second-list-drift]]
    เหตุผลที่ต้องบันทึก: log ของ DualLogger ตัดผลเครื่องมือทิ้ง 73% ทำให้รอบที่พัง
    เล่นซ้ำไม่ได้ และ SOB2-29 ยังจำลองไม่ได้จนถึงวันนี้ — ดู core/history_recorder.py
    """
    kw = dict(agent=agent, temperature=temperature, model=model, timeout=timeout, think=think,
              base_url=base_url, num_ctx=num_ctx, num_predict=num_predict, tools=tools)
    refused = _cap_refusal()
    if refused:
        return refused
    primary = settings.get_llm_config(agent)
    used_model = model or primary.get("model")
    fb = None if (model or base_url) else fallback_config(agent)
    spent_key = (primary.get("agent"), primary.get("model"))
    if fb and _SPENT.get(spent_key, 0) > time.time():
        resp = _query_qwen_impl(messages, _cfg=fb, **kw)
        used_model = fb["model"]
    else:
        resp = _query_qwen_impl(messages, **kw)
        spent = quota_spent(resp) if fb else 0.0
        wait = spent or (overloaded(resp) if fb else 0.0)
        if wait:
            _SPENT[spent_key] = time.time() + wait
            until = time.strftime("%H:%M", time.localtime(time.time() + wait))
            why = "quota spent" if spent else "overloaded"
            logger.warning(f"↪️ {primary.get('agent')}: {primary.get('model')} {why} — "
                           f"falling back to {fb['model']} until ~{until}")
            print(f"↪️ {primary.get('agent')}: {primary.get('model')} {why} → {fb['model']} "
                  f"until ~{until}", flush=True)
            resp = _query_qwen_impl(messages, _cfg=fb, **kw)
            used_model = fb["model"]
    _note_spent(primary.get("agent") or agent,
                fb if used_model == (fb or {}).get("model") else primary, resp)
    try:
        from core.history_recorder import record_call
        record_call(messages, resp, agent=primary.get('agent') or agent, model=used_model)
    except Exception:
        pass                     # การบันทึกพังต้องไม่ทำให้รอบงานพัง
    return resp


def _query_qwen_impl(messages: list, agent: str = None, temperature: float = None,
                     model: str = None, timeout: int = None, think: bool = None,
                     base_url: str = None, num_ctx: int = None,
                     num_predict: int = None, tools: list = None, _cfg: dict = None) -> str:
    """
    ✅ Raw Function: ยิง Request ตรงๆ พร้อม Streaming output
    ใช้สำหรับ Conversation ทั่วไปของ Agent

    agent: ชื่อ agent — resolve config ต่อ agent (provider/model/base_url/temperature/num_ctx/
           num_predict/timeout) จาก settings.get_llm_config() ถ้าไม่ระบุ ใช้ CURRENT_AGENT_NAME
    ค่าที่ส่งมาตรงๆ (model, base_url, temperature, timeout, ...) จะ override config ต่อ agent เสมอ
    think: thinking mode — True=enable, False=disable, None=model default
           ปิดสำหรับ structured output (CSV, JSON) เพื่อลด hallucination
           ใช้ได้ทั้ง Ollama (think) และ DeepSeek (thinking.type) — ฝั่ง hosted จำเป็นกว่าอีก
           เพราะ v4-flash/v4-pro เปิด thinking เป็น default และข้อความคิดหลุดมาใน content ได้

    Provider ถูกเลือกต่อ agent (LLM_PROVIDER / <AGENT>_PROVIDER) จึงย้ายทีละตัวได้
    """
    # ── RUN TOKEN CAP (SCRUM-61): agent ที่วน = เผา token จนกว่าตาคนจะเห็น — ตัดที่ต้นทาง
    # เดียวที่ทุก agent ต้องผ่าน. เกิน cap → คืน error string (convention ของ query_qwen)
    # ทุก call ถัดไปของ run นั้นโดนปฏิเสธทันทีแบบไม่แตะโมเดล → loop จบเองที่ max_steps
    # โดยไม่เผาต่อ. fail-open: อ่านยอดไม่ได้ = ไม่บล็อก (ห้ามให้ตัวเซฟเงินทำงานจริงล่ม)
    refused = _cap_refusal()
    if refused:
        return refused

    cfg = _cfg or settings.get_llm_config(agent)
    model_name  = model or cfg["model"]
    base_url    = base_url or cfg["base_url"]
    temperature = cfg["temperature"] if temperature is None else temperature
    timeout     = timeout or cfg["timeout"]
    num_ctx     = num_ctx or cfg["num_ctx"]
    num_predict = num_predict or cfg["num_predict"]

    raw_payload = json.dumps(messages, ensure_ascii=False)
    char_count = len(raw_payload)
    est_tokens = char_count // 4

    logger.debug(f"📦 Outgoing Request Size: {char_count:,} chars (~{est_tokens:,} tokens)")

    # LLM_CLIENT / <AGENT>_LLM_CLIENT = langchain → core/llm_langchain.py (same contract: text
    # in, text or "Error: …" out, usage through _record_usage). Default native.
    from core.config import env_value as _env_value
    _client = (_env_value(f"{(cfg['agent'] or '').upper()}_LLM_CLIENT") or settings.LLM_CLIENT
               or "native").strip().lower()
    if _client == "langchain":
        from core.llm_langchain import chat as _langchain_chat
        return _langchain_chat(messages, cfg, model_name, base_url, temperature, timeout,
                               num_ctx, num_predict, think, tools=tools)
    if tools:
        # native tool-calling needs the LangChain client; the requests path stays text mode
        logger.warning(f"{cfg['agent']}: TOOL_MODE=native needs LLM_CLIENT=langchain — sending as text")

    if cfg["provider"] != "ollama":
        try:
            return _chat_openai(messages, cfg, model_name, base_url, temperature,
                                timeout, num_predict, think)
        except requests.exceptions.Timeout:
            logger.error(f"Connection Timed Out after {timeout}s")
            return f"Error: Timeout ({cfg['provider']} took too long)"
        except Exception as e:
            logger.exception("Unexpected Error")
            return f"Error: {str(e)}"

    api_url = f"{base_url}/api/chat"

    logger.info(f"📡 Connecting to Ollama at {api_url} | agent={cfg['agent'] or '-'} | "
                f"Model: {model_name} | ctx={num_ctx} | think={think}")

    payload = {
        "model": model_name,
        "messages": messages,
        "stream": True,
        # keep the (18GB) model resident in VRAM between agent steps. Ollama's default is 5min —
        # a chain with a gap longer than that (tool exec, a slow retry) unloads the model, so the
        # NEXT call cold-reloads it and its first token lands after >100s → Cloudflare 524. 30m
        # spans any realistic step gap; the model still unloads once the chain goes idle.
        "keep_alive": settings.OLLAMA_KEEP_ALIVE,
        "options": {
            # per-agent num_ctx. The old 32k ceiling was an OLLAMA constraint — a bigger window
            # blew up the KV cache on the self-hosted 32B and hung the pod (timeout 524). It still
            # applies HERE, on the Ollama path. It does NOT apply to a hosted provider: this whole
            # options block is skipped for OpenAI-compatible calls, where num_ctx survives only as
            # core.history_trim's budget and can be far larger (DeepSeek serves 1M).
            "num_ctx": num_ctx,
            # per-agent num_predict (default 8k) — cap กัน degeneration loop ปั่น output ไม่หยุด
            "num_predict": num_predict,
            "temperature": temperature,
            "top_k": 40,
            "top_p": 0.85,
            "repeat_penalty": 1.1
        }
    }

    if think is not None:
        payload["think"] = think

    max_retries = 3
    for attempt in range(max_retries):
        try:
            logger.debug("⏳ Sending request... (Waiting for headers)")

            with _SESSION.post(api_url, json=payload, stream=True, timeout=timeout) as response:
                if response.status_code != 200:
                    error_msg = f"Error: Server returned {response.status_code} - {response.text}"
                    logger.error(error_msg)
                    return error_msg

                logger.debug(f"✅ Connected! Status Code: {response.status_code}")
                print("🤖 AI: ", end="", flush=True)

                full_content = ""

                for line in response.iter_lines():
                    if line:
                        try:
                            body = json.loads(line)
                            content = body.get("message", {}).get("content", "")

                            if content:
                                print(content, end="", flush=True)
                                full_content += content

                            if body.get("done", False):
                                total_duration = body.get("total_duration", 0) / 1e9
                                eval_duration = body.get("eval_duration", 0) / 1e9
                                out_tokens = body.get("eval_count", 0)
                                in_tokens = body.get("prompt_eval_count", 0)
                                logger.info(f"🏁 Done in {total_duration:.2f}s "
                                            f"(in={in_tokens} out={out_tokens} tokens)")
                                # same writer both providers use — a self-hosted model has no
                                # prompt cache, hence cached_in stays NULL here
                                _record_usage(cfg, model_name, "ollama", in_tokens, out_tokens,
                                              total_duration, eval_duration)

                        except json.JSONDecodeError:
                            continue

                print("\n")
                return full_content

        except requests.exceptions.ConnectionError:
            logger.warning(f"⚠️ Connection Refused. Retrying in 5s... (attempt {attempt + 1}/{max_retries})")
            time.sleep(5)
            continue

        except requests.exceptions.Timeout:
            logger.error(f"Connection Timed Out after {timeout}s")
            return "Error: Timeout (Ollama took too long)"

        except Exception as e:
            logger.exception("Unexpected Error")
            return f"Error: {str(e)}"

    return "Error: Failed to connect after retries"


def warmup_ollama(model: str = None, agent_name: str = None, timeout: int = 480) -> bool:
    """
    บังคับโหลด model ขึ้น VRAM ล่วงหน้า (num_predict=1)
    Pod ใหม่ครั้งแรกต้องโหลด ~18GB ซึ่งเกิน timeout 120s ของ query_qwen —
    ถ้าไม่ warm-up ทุก agent/MCP tool จะ timeout วน 3 attempts ทั้งที่ pod ปกติดี
    เรียกตอน start ของ runner/MCP server — ล้มเหลวได้เงียบๆ (ไม่ block งานจริง)

    agent_name: warm ที่ endpoint + model ของ agent นั้น (per-agent base_url) — ควรส่งมาเสมอ
    """
    cfg = settings.get_llm_config(agent_name)
    model_name = model or cfg["model"]
    base_url = cfg["base_url"]
    # Nothing to warm on a hosted API — there is no VRAM to load and no cold-start to pay for.
    if cfg["provider"] != "ollama":
        logger.info(f"⏭️  Warmup skipped — {cfg['agent'] or '-'} runs on '{cfg['provider']}' "
                    f"(hosted, no model to load)")
        return True
    try:
        logger.info(f"🔥 Warming up {model_name} at {base_url} (agent={cfg['agent'] or '-'}) ...")
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": "ok"}],
            "stream": False,
            "options": {"num_predict": 1}
        }
        resp = _SESSION.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
        if resp.status_code == 200:
            load_s = resp.json().get("load_duration", 0) / 1e9
            logger.info(f"🔥 Warmup done: {model_name} ready (load {load_s:.1f}s)")
            return True
        logger.warning(f"⚠️ Warmup got HTTP {resp.status_code}: {resp.text[:150]}")
        return False
    except Exception as e:
        logger.warning(f"⚠️ Warmup failed for {model_name}: {e}")
        return False


class LLMQueryError(Exception):
    """query_qwen ล้มเหลวครบทุก attempt (ทั้ง exception และ error string)"""


def query_qwen_with_retry(messages: list, max_attempts: int = 3, **kwargs) -> str:
    """
    Wrapper รอบ query_qwen สำหรับ agent loop:
    query_qwen รายงาน transport failure (404, timeout, connection refused)
    เป็น string "Error: ..." แทนการ raise — ต้องเช็คทั้งสองแบบ

    Retry สูงสุด max_attempts ครั้ง พร้อม backoff 5s, 10s, ...
    คืน content เมื่อสำเร็จ / raise LLMQueryError เมื่อล้มเหลวครบทุกครั้ง
    """
    last_error = None
    for attempt in range(max_attempts):
        try:
            response = query_qwen(messages, **kwargs)
            if isinstance(response, dict):
                content = response.get('message', {}).get('content', '') or response.get('content', '')
            else:
                content = str(response)
        except Exception as e:
            last_error = str(e)
            logger.error(f"❌ Error querying LLM (attempt {attempt + 1}/{max_attempts}): {e}")
            if attempt < max_attempts - 1:
                time.sleep(5 * (attempt + 1))
            continue

        if content.strip().startswith("Error:"):
            last_error = content.strip()
            logger.warning(f"⚠️ LLM transport error (attempt {attempt + 1}/{max_attempts}): {last_error}")
            # a spent balance or a daily cap answers the same in 5 s (OLY-59: three 402s in a row)
            if quota_spent(last_error) >= LONG_SPENT_S:
                logger.warning("⏸️ the provider says its quota/balance is spent — not asked again")
                break
            if attempt < max_attempts - 1:
                time.sleep(5 * (attempt + 1))
            continue

        return content

    raise LLMQueryError(last_error or "Unknown LLM error")