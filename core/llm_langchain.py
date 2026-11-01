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
  headers) does not cover this path.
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
    if num_predict and num_predict > 0:
        kw["max_tokens"] = num_predict
    if think is not None:
        kw["extra_body"] = {"thinking": {"type": "enabled" if think else "disabled"}}
    return ChatOpenAI(**kw)


def _text_of(chunk) -> str:
    c = getattr(chunk, "content", "")
    if isinstance(c, str):
        return c
    if isinstance(c, list):   # content blocks (langchain-core v1 output_version)
        return "".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return str(c or "")


def chat(messages, cfg, model_name, base_url, temperature, timeout, num_ctx, num_predict,
         think=None) -> str:
    """Stream one reply; returns the reply text or an "Error: …" string."""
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

    started = time.perf_counter()
    first_token_at = None
    full_content = ""
    reasoning_chars = 0
    usage = None
    print("🤖 AI: ", end="", flush=True)
    try:
        for chunk in llm.stream(messages):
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
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status_code", None)
        msg = str(getattr(e, "message", None) or e)[:400]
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
