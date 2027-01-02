"""LangChain as the model layer behind query_qwen — step 1 of "ไป LangChain" (1 Nov 2026).

What this is: the SAME call `core.llm_client._chat_openai` / the Ollama branch make, routed
through LangChain chat models (`ChatOpenAI` for any OpenAI-compatible provider — DeepSeek,
OpenRouter —, `ChatOllama` for a local/pod Ollama) so a provider switch is a `.env` change and
the LangChain ecosystem (callbacks, bind_tools later) is one import away. Selected by
`LLM_CLIENT` (global) or `<AGENT>_LLM_CLIENT`; the default is `langchain` since the live A/B
(tools/ab_llm_client.py, Apollo on DeepSeek, two rounds) returned identical replies and token
counts. `native` is the fallback and stays in core/llm_client.py untouched.

What this is NOT: a protocol change. The agents still speak the text protocol — one
{"action": …} JSON per turn, code detached in a markdown block — and the reply goes back to the
same parser, history recorder and token cap. Native tool-calling (`bind_tools`) is step 2 and is
a per-agent decision measured against this text mode (Apollo first).

Contract kept from llm_client, because four files depend on it:
- errors are RETURNED as "Error: …" strings, never raised (query_qwen_with_retry turns them
  into LLMQueryError after the retries)
- a reasoning model's thinking is printed but NEVER enters the returned text (it is full of
  braces and would poison the action parser); `think=False` is forwarded as DeepSeek's
  `thinking: {type: disabled}` / Ollama's `reasoning=False`
- usage goes through `_record_usage` so spend stays comparable across the switch; cached
  prompt tokens come from `input_token_details.cache_read`
- the API-key/endpoint mismatch check runs BEFORE any network call (same helper)

Known differences:
- the openai SDK uses httpx, not requests, so `core.network_fix` (IPv4 preference, Chrome
  headers) does not cover this path. Its IPv4 preference is repeated here (`_ipv4_client`, since
  12 Dec 2026, when DeepSeek's IPv6 handshakes failed 11 of 15 times), and a connection that broke
  before the request was sent is asked again (`_with_connect_retry`, LLM_CONNECT_RETRIES).
- cached prompt tokens come only from `prompt_tokens_details.cached_tokens` (langchain-openai
  does not map DeepSeek's older top-level `prompt_cache_hit_tokens`). DeepSeek sends both, so
  the live run reports cached_in correctly; a provider sending only the old field would record
  NULL here where `native` records the number. If a hosted provider starts timing out
on IPv6 here while `native` is fine, that is where to look.
"""
import time
import logging

from core.config import settings

logger = logging.getLogger("LLMClient")


def _err_text(e) -> str:
    """The provider's own words for a failed call. openai's APIStatusError puts only "Error code: 429"
    in `message` when the body is not a dict (Gemini's streamed 429 is a list) — the quota details
    and the "retry in …" that core/llm_client.quota_spent reads live in `body` (ONODE-53, 9 Nov 2026)."""
    msg = str(getattr(e, "message", None) or e)
    body = getattr(e, "body", None)
    if body and str(body) not in msg:
        msg = f"{msg} - {body}"
    return msg[:800]


_IPV4_CLIENT = None


def _ipv4_client():
    """One shared httpx client for the openai SDK that connects over IPv4 only (12 Dec 2026).

    core.network_fix prefers IPv4 for `requests` (urllib3); the openai SDK uses httpx, which tried
    IPv6 first. That day api.deepseek.com answered the TLS handshake 15/15 over IPv4 and 4/15 over
    IPv6 from this machine (curl -4 / -6, exit 35 = reset), so every LangChain call mostly failed
    while `native` worked — the "known difference" this module's docstring had warned about.
    Binding the local address to 0.0.0.0 makes httpx open IPv4 sockets only. LLM_IPV4=0 turns it
    off (an IPv6-only network). openai's DefaultHttpxClient keeps the SDK's own limits/redirects;
    env proxies still apply (httpx mounts them beside the transport)."""
    global _IPV4_CLIENT
    if not settings.LLM_IPV4:
        return None
    if _IPV4_CLIENT is None:
        import importlib
        import openai
        # the transport must come from the package the SDK's client is built on: openai 3.x
        # ships its own fork (httpx2), and an httpx transport inside an httpx2 client fails
        # every request on an assert (found by evals/test_llm_connect_retry.py §6)
        pkg = importlib.import_module(openai.DefaultHttpxClient.__mro__[1].__module__.split(".")[0])
        _IPV4_CLIENT = openai.DefaultHttpxClient(
            transport=pkg.HTTPTransport(local_address="0.0.0.0"))
    return _IPV4_CLIENT


def _make_model(cfg, model_name, base_url, temperature, timeout, num_ctx, num_predict, think):
    """The LangChain chat model for this call. Factored out so evals can swap in a fake."""
    if cfg["provider"] == "ollama":
        from langchain_ollama import ChatOllama
        kw = dict(model=model_name, base_url=base_url, temperature=temperature, num_ctx=num_ctx,
                  num_predict=num_predict, keep_alive=settings.OLLAMA_KEEP_ALIVE, top_k=40,
                  top_p=0.85, repeat_penalty=1.1)
        if think is not None:
            kw["reasoning"] = bool(think)
        return ChatOllama(**kw)
    from langchain_openai import ChatOpenAI
    kw = dict(model=model_name, base_url=base_url, api_key=cfg.get("api_key") or "",
              temperature=temperature, top_p=0.85, timeout=timeout, max_retries=0,
              streaming=True, stream_usage=True)
    client = _ipv4_client()
    if client is not None:
        kw["http_client"] = client
    extra = {}
    if num_predict and num_predict > 0:
        if "api.openai.com" in str(base_url or ""):
            kw["max_tokens"] = num_predict
        else:
            # langchain-openai sends max_tokens as `max_completion_tokens` (OpenAI's newer name).
            # DeepSeek ignores that key and stops at its own default, 8192 — every agent on this
            # path was capped there whatever <AGENT>_NUM_PREDICT said (found 2 Jan 2027: DECO-86's
            # mockup was cut mid-HTML at out=8192 six turns running; the same call with max_tokens
            # wrote 14,999). Other OpenAI-compatible hosts all read the classic key.
            extra["max_tokens"] = num_predict
    from core.llm_client import speaks_thinking_param
    if think is not None and speaks_thinking_param(base_url):
        extra["thinking"] = {"type": "enabled" if think else "disabled"}
    if extra:
        kw["extra_body"] = extra
    return ChatOpenAI(**kw)


def _text_of(chunk) -> str:
    c = getattr(chunk, "content", "")
    if isinstance(c, str):
        return c
    if isinstance(c, list):   # content blocks (langchain-core v1 output_version)
        return "".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return str(c or "")


def _as_action_text(content: str, tool_calls: list) -> str:
    """A native tool call, spoken back in the loop's own text protocol.

    The loop reads ONE {"action": …, "args": …} per turn (strict atomicity), so only the first
    tool call is kept; any prose the model wrote before it is kept too (it is where a reference-
    pattern code block would be). The JSON is machine-written here, so it always parses."""
    import json
    from core.parser import _unwrap_action_envelope
    call = tool_calls[0]
    # a native call sometimes nests its parameters one level down — {"args": {"file_path": …}} —
    # the same envelope the DSML translators already flatten (Artemis, ONODE-12 amend round,
    # 6 Nov 2026: read_file() / run_project_checks() "got an unexpected keyword argument 'args'")
    name, args = _unwrap_action_envelope(call.get("name"), call.get("args") or {})
    action = json.dumps({"action": name, "args": args}, ensure_ascii=False)
    text = (content or "").strip()
    if len(tool_calls) > 1:
        logger.warning(f"[native] {len(tool_calls)} tool calls in one reply — keeping the first "
                       f"({call.get('name')}); one action per turn")
    return (text + "\n\n" + action) if text else action


def _chat_native(llm, messages, cfg, model_name, tools):
    """bind_tools + one non-streamed call; returns (text_for_the_loop, usage, seconds)."""
    started = time.perf_counter()
    msg = llm.bind_tools(tools).invoke(messages)
    took = time.perf_counter() - started
    calls = list(getattr(msg, "tool_calls", None) or [])
    content = _text_of(msg)
    thinking = (getattr(msg, "additional_kwargs", None) or {}).get("reasoning_content")
    if thinking:
        print(thinking)
    out = _as_action_text(content, calls) if calls else content
    if not calls:
        # a tool call whose arguments are not JSON (a value cut at the output limit, mostly) lands
        # in `invalid_tool_calls` and the reply looks EMPTY — say what arrived, so the loop can tell
        # the model instead of "no action found" (core/parser.why_no_action reads this marker)
        bad = list(getattr(msg, "invalid_tool_calls", None) or [])
        if bad:
            from core.parser import NATIVE_UNREADABLE, shown_unreadable
            b = bad[0]
            out = ((content.strip() + "\n") if content and content.strip() else "") + (
                f"{NATIVE_UNREADABLE} {b.get('name') or '?'} — "
                f"{str(b.get('error') or 'arguments are not valid JSON')[:160]}; arguments began "
                f"{shown_unreadable(str(b.get('args') or ''))[:200]!r}]")
    print("🤖 AI: " + out + "\n")
    logger.info(f"🔧 [native] {len(calls)} tool call(s): {[c.get('name') for c in calls]}")
    return out, (getattr(msg, "usage_metadata", None) or {}), took


def _with_connect_retry(fn, cfg, sent=lambda: False):
    """fn() — asked again when its connection broke before the request was sent (TLS handshake
    reset, TCP connect), up to LLM_CONNECT_RETRIES (core/llm_client.never_sent). `sent()` True =
    a reply had started arriving, so the failure is the caller's to report, never re-sent."""
    from core.llm_client import connect_retry_wait
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            wait = 0.0 if sent() else connect_retry_wait(e, attempt, cfg)
            if not wait:
                raise
            time.sleep(wait)
            attempt += 1


def chat(messages, cfg, model_name, base_url, temperature, timeout, num_ctx, num_predict,
         think=None, tools=None) -> str:
    """Stream one reply; returns the reply text or an "Error: …" string. With `tools` (native
    tool-calling, core/tool_schema.py) the reply is the tool call spoken as the loop's text
    protocol — see _as_action_text."""
    from core.llm_client import _record_usage, api_key_problem

    if cfg["provider"] != "ollama":
        problem = api_key_problem(cfg, base_url)
        if problem:
            return problem

    logger.info(f"📡 [langchain] {cfg['provider']} at {base_url} | agent={cfg['agent'] or '-'} | "
                f"Model: {model_name} | think={think}")
    try:
        llm = _make_model(cfg, model_name, base_url, temperature, timeout, num_ctx, num_predict, think)
    except Exception as e:  # noqa: BLE001
        logger.exception("could not build the LangChain model")
        return f"Error: {type(e).__name__}: {e}"

    if tools:
        try:
            out, usage, took = _with_connect_retry(
                lambda: _chat_native(llm, messages, cfg, model_name, tools), cfg)
        except Exception as e:  # noqa: BLE001
            status = getattr(e, "status_code", None)
            msg = _err_text(e)
            logger.error(f"❌ [langchain native] {type(e).__name__}: {msg}")
            return (f"Error: Server returned {status} - {msg}" if status
                    else f"Error: {type(e).__name__}: {msg}")
        in_tokens = int(usage.get("input_tokens") or 0)
        out_tokens = int(usage.get("output_tokens") or 0)
        cached_in = (usage.get("input_token_details") or {}).get("cache_read")
        cached_in = None if cached_in is None else int(cached_in)
        logger.info(f"🏁 Done in {took:.2f}s (in={in_tokens} out={out_tokens} tokens"
                    f"{'' if cached_in is None else f' cached_in={cached_in}'}) [langchain native]")
        _record_usage(cfg, model_name, cfg["provider"], in_tokens, out_tokens, took, took,
                      cached_in=cached_in)
        return out

    started = time.perf_counter()
    first_token_at = None
    full_content = ""
    reasoning_chars = 0
    usage = None
    got = []                     # any chunk at all = the request went out; never re-sent

    def _stream_once():
        nonlocal first_token_at, full_content, reasoning_chars, usage
        for chunk in llm.stream(messages):
            got.append(1)
            thinking = (getattr(chunk, "additional_kwargs", None) or {}).get("reasoning_content")
            if thinking:
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                reasoning_chars += len(thinking)
                print(thinking, end="", flush=True)
            text = _text_of(chunk)
            if text:
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                print(text, end="", flush=True)
                full_content += text
            if getattr(chunk, "usage_metadata", None):
                usage = chunk.usage_metadata

    print("🤖 AI: ", end="", flush=True)
    try:
        _with_connect_retry(_stream_once, cfg, sent=lambda: bool(got))
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status_code", None)
        msg = _err_text(e)
        logger.error(f"❌ [langchain] {type(e).__name__}: {msg}")
        if status:
            return f"Error: Server returned {status} - {msg}"
        if "timeout" in type(e).__name__.lower() or "timed out" in msg.lower():
            return f"Error: Timeout ({cfg['provider']} took too long)"
        return f"Error: {type(e).__name__}: {msg}"

    total_duration = time.perf_counter() - started
    eval_duration = (time.perf_counter() - first_token_at) if first_token_at else 0.0
    usage = usage or {}
    in_tokens = int(usage.get("input_tokens") or 0)
    out_tokens = int(usage.get("output_tokens") or 0)
    cached_in = (usage.get("input_token_details") or {}).get("cache_read")
    cached_in = None if cached_in is None else int(cached_in)
    cache_note = "" if cached_in is None else f" cached_in={cached_in}"
    think_note = f" thinking={reasoning_chars}c" if reasoning_chars else ""
    logger.info(f"🏁 Done in {total_duration:.2f}s (in={in_tokens} out={out_tokens} tokens"
                f"{cache_note}{think_note}) [langchain]")
    _record_usage(cfg, model_name, cfg["provider"], in_tokens, out_tokens,
                  total_duration, eval_duration, cached_in=cached_in)
    print("\n")
    return full_content
