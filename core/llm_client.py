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


def query_qwen(messages: list, temperature: float = 0.2, model: str = None, timeout: int = 120,
               think: bool = None) -> str:
    """
    ✅ Raw Function: ยิง Request ตรงๆ พร้อม Streaming output
    ใช้สำหรับ Conversation ทั่วไปของ Agent
    model: ถ้าไม่ระบุจะใช้ settings.MODEL_NAME (default fallback)
    timeout: seconds to wait for response (default 120, Hephaestus ควรใช้ 300)
    think: Qwen3 thinking mode — True=enable, False=disable, None=model default
           ปิดสำหรับ structured output (CSV, JSON) เพื่อลด hallucination
    """
    model_name = model or settings.MODEL_NAME

    raw_payload = json.dumps(messages, ensure_ascii=False)
    char_count = len(raw_payload)
    est_tokens = char_count // 4

    logger.debug(f"📦 Outgoing Request Size: {char_count:,} chars (~{est_tokens:,} tokens)")

    api_url = f"{settings.OLLAMA_BASE_URL}/api/chat"

    logger.info(f"📡 Connecting to Ollama at {api_url} | Model: {model_name} | think={think}")

    payload = {
        "model": model_name,
        "messages": messages,
        "stream": True,
        "options": {
            # 32k (override ได้ผ่าน NUM_CTX env) — 64k ทำ KV cache บวมจน pod 32B แฮงค์/timeout 524
            # prompt ใหญ่สุดของ agent (Hephaestus) ~15k tokens จึงเหลือ headroom พอ
            "num_ctx": int(os.getenv("NUM_CTX", "32000")),
            # cap กัน degeneration loop ปั่น output ไม่หยุด (Athena เคยไล่ boundary +1 char ถึง TC-088)
            # เทิร์นที่ยาวสุดโดยชอบธรรม (worksheet + CSV 12 เคส) ~5-6k tokens — 8k เหลือ headroom
            "num_predict": int(os.getenv("NUM_PREDICT", "8000")),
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
                                tokens = body.get("eval_count", 0)
                                logger.info(f"🏁 Done in {total_duration:.2f}s (Tokens: {tokens})")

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


def warmup_ollama(model: str = None, timeout: int = 480) -> bool:
    """
    บังคับโหลด model ขึ้น VRAM ล่วงหน้า (num_predict=1)
    Pod ใหม่ครั้งแรกต้องโหลด ~18GB ซึ่งเกิน timeout 120s ของ query_qwen —
    ถ้าไม่ warm-up ทุก agent/MCP tool จะ timeout วน 3 attempts ทั้งที่ pod ปกติดี
    เรียกตอน start ของ runner/MCP server — ล้มเหลวได้เงียบๆ (ไม่ block งานจริง)
    """
    model_name = model or settings.MODEL_NAME
    try:
        logger.info(f"🔥 Warming up {model_name} at {settings.OLLAMA_BASE_URL} ...")
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": "ok"}],
            "stream": False,
            "options": {"num_predict": 1}
        }
        resp = _SESSION.post(f"{settings.OLLAMA_BASE_URL}/api/chat", json=payload, timeout=timeout)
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