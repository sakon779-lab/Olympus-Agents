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
sys.stdout.reconfigure(encoding='utf-8')

# RunPod/Cloudflare LLM proxy sits behind a UA bot filter → browser session.
# Embeddings hit localhost (harmless to share the same session).
_SESSION = make_session(browser=True)

# ✅ Setup Logger
logger = logging.getLogger("LLM_Client")

def allowed_gai_family():
    return socket.AF_INET

# ✅ Import LangChain (Optional)
try:
    from langchain_ollama import ChatOllama
except ImportError:
    ChatOllama = None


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

    # 🎯 1. ถ้าไม่ได้ระบุ Model มา ให้ใช้ค่า Default จาก Config (nomic-embed-text)
    target_model = model or getattr(settings, "EMBEDDING_MODEL", "nomic-embed-text")

    try:
        # ดึง URL ของเครื่อง Local จาก Config
        local_ollama_url = getattr(settings, "OLLAMA_LOCAL_URL", "http://localhost:11434")

        # ตรวจสอบขนาดข้อความก่อนส่ง (ป้องกัน context length exceeded)
        # nomic-embed-text รับได้สูงสุด 8192 chars (≈2048 tokens) ปลอดภัยสุด
        if len(text) > 8192:
            logger.warning(f"Text too long ({len(text)} chars), truncating to 8192 chars for nomic-embed-text")
            text = text[:8192]

        # ใช้ Session ที่ถูก patch ด้วย network_fix
        response = _SESSION.post(
            f"{local_ollama_url}/api/embed",
            json={"model": target_model, "input": text, "options": {"num_ctx": 2048}}
        )

        if response.status_code == 200:
            embeddings = response.json().get("embeddings", [])
            if embeddings:
                return embeddings[0]
        else:
            logger.error(f"❌ Embedding API Error: Status {response.status_code} - {response.text}")

    except Exception as e:
        logger.error(f"❌ Local Embedding Error: {e}")

    return []


def query_qwen(messages: list, agent: str = None, temperature: float = None, model: str = None,
               timeout: int = None, think: bool = None, base_url: str = None,
               num_ctx: int = None, num_predict: int = None) -> str:
    """
    ✅ Raw Function: ยิง Request ตรงๆ พร้อม Streaming output
    ใช้สำหรับ Conversation ทั่วไปของ Agent

    agent: ชื่อ agent — resolve config ต่อ agent (model/base_url/temperature/num_ctx/num_predict/timeout)
           จาก settings.get_llm_config() ถ้าไม่ระบุ ใช้ CURRENT_AGENT_NAME แล้ว fallback global
    ค่าที่ส่งมาตรงๆ (model, base_url, temperature, timeout, ...) จะ override config ต่อ agent เสมอ
    think: Qwen3 thinking mode — True=enable, False=disable, None=model default
           ปิดสำหรับ structured output (CSV, JSON) เพื่อลด hallucination
    """
    cfg = settings.get_llm_config(agent)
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
            # per-agent num_ctx (default 32k) — 64k ทำ KV cache บวมจน pod 32B แฮงค์/timeout 524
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
                                # persist per-call token usage, tagged by agent (best-effort)
                                try:
                                    from core.token_usage import record
                                    from core.agent_context import get_run_id, get_issue_key
                                    record(cfg["agent"], model_name, in_tokens, out_tokens,
                                           total_duration, eval_duration,
                                           run_id=get_run_id(), issue_key=get_issue_key())
                                except Exception:
                                    pass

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
            if attempt < max_attempts - 1:
                time.sleep(5 * (attempt + 1))
            continue

        return content

    raise LLMQueryError(last_error or "Unknown LLM error")