# -*- coding: utf-8 -*-
"""SCRUM-54: VLM client — อ่านรูป (UI mockup/screenshot) เป็นข้อความ UI contract

ดีไซน์ provider-agnostic ตามที่ user เคาะ — สลับด้วย .env ล้วนๆ ไม่แตะโค้ด:

    default (5 พ.ย. 2026, user เคาะ): DeepSeek — VLM_PROVIDER=openai-compatible,
      VLM_BASE_URL=https://api.deepseek.com/v1, VLM_MODEL=deepseek-flash (vision อยู่ในตัว flash,
      ราคาเท่า text, รูปละ ≤384 token; VLM_API_KEY ว่าง = LLM_API_KEY). A/B กับ mockup จริงของ
      PLRS-97/98/99: ทุก label, ตาราง 6 แถว, ตัวเลข, ปุ่มที่หายในแถว COMPLETED ถูกหมด; จุดอ่อน
      ช↔ซ ("ราคา/ซม.", "ซอง A-01") — ผู้บริโภค UI contract อย่าเทียบ exact ที่สองตัวนี้
    เดิม (22 ก.ค. – 5 พ.ย.): VLM_PROVIDER=ollama, VLM_MODEL=qwen2.5vl:7b บนเครื่อง — ของ
      confidential ไม่ออกนอกเครื่อง แต่โมเดลไม่เคยถูก pull ที่นี่ VLM จึงคืน "" เงียบๆ มาตลอด;
      ยังใช้ได้เป็นเลนสำรอง/งาน bulk (qwen3-vl:8b ~6GB)
    gemini: VLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai,
      VLM_MODEL=gemini-2.0-flash, VLM_API_KEY=...

ทั้งสอง provider เดินผ่าน describe_image() ตัวเดียว — ผู้เรียกไม่รู้จัก provider เลย
fail-open เหมือน reranker: VLM พัง = คืน "" ผู้เรียกข้ามรูปนั้นไป ห้ามทำ ticket sync ล่ม
"""
import base64
import logging

import requests

from core.config import settings

logger = logging.getLogger("VLMClient")

# prompt เดียวใช้ทุก provider — สกัดเป็น "contract" ที่ agent เอาไปเทียบงานได้ ไม่ใช่คำบรรยายรูป
UI_CONTRACT_PROMPT = """You are reading a UI mockup or screenshot attached to a software ticket.
Extract a precise UI contract in the ticket's working language (Thai stays Thai, English stays English):
1. Screen/page name and purpose (one line)
2. Every visible control: buttons (exact label text), inputs (label + placeholder), links, dropdowns
3. Every visible message: headings, errors, empty-state text — VERBATIM, in quotes
4. Layout facts that matter: what is next to what, what is disabled/hidden
5. Numbers shown: prices, counts, limits, times — exactly as displayed
6. Tables and lists: column headers, then EVERY row verbatim as `col | col | col`
   (row data like plate numbers, times, and statuses IS the contract — do not summarize
   or skip rows)
Do NOT invent controls you cannot see. If part of the image is unreadable, say so.
Output as a compact bullet list, no preamble."""


MIN_SIDE_PX = 1200   # mockup ทั่วไป ~600px — ฟอนต์ไทยเล็กจน OCR เพี้ยน ("จองคันนี้"→"จงคานี")
MAX_SIDE_PX = 2400   # เพดานกันรูปที่ใหญ่อยู่แล้วบวมเกินจำเป็น (token/VRAM)


def _upscale_for_ocr(image_bytes: bytes) -> bytes:
    """ขยายรูปเล็กก่อนส่ง VLM — วัดจริง (PLRS-98): รูป ~600px อ่านไทยตัวใหญ่/ตัวเลข/อังกฤษถูก
    แต่ไทยฟอนต์เล็กเพี้ยนเป็นระบบ ("จงคานี", "หนังสือ", "ปั้มนำทาง") ⇒ ขยายด้าน
    สั้นสุดขึ้นถึง MIN_SIDE_PX ด้วย LANCZOS ช่วย OCR โดยไม่แตะโมเดล
    fail-open: อ่านรูปไม่ออก/PIL ไม่มี = ส่ง bytes เดิม"""
    try:
        import io as _io

        from PIL import Image

        img = Image.open(_io.BytesIO(image_bytes))
        w, h = img.size
        short = min(w, h)
        if short >= MIN_SIDE_PX:
            return image_bytes
        scale = min(MIN_SIDE_PX / short, MAX_SIDE_PX / max(w, h))
        if scale <= 1.0:
            return image_bytes
        img = img.convert("RGB").resize((round(w * scale), round(h * scale)),
                                        Image.LANCZOS)
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        logger.info(f"🔍 upscaled {w}x{h} -> {img.size[0]}x{img.size[1]} for OCR")
        return buf.getvalue()
    except Exception as e:
        logger.warning(f"⚠️ upscale skipped ({e}) — sending original image")
        return image_bytes


def _image_to_b64(image_bytes: bytes) -> str:
    return base64.b64encode(image_bytes).decode("ascii")


def _via_ollama(image_bytes: bytes, prompt: str) -> str:
    base = settings.VLM_BASE_URL or settings.OLLAMA_LOCAL_URL
    r = requests.post(
        f"{base.rstrip('/')}/api/chat",
        json={
            "model": settings.VLM_MODEL,
            "messages": [{"role": "user", "content": prompt,
                          "images": [_image_to_b64(image_bytes)]}],
            "stream": False,
            # รูป UI ต้องการความแม่น ไม่ใช่ความคิดสร้างสรรค์
            "options": {"temperature": 0.1},
        },
        timeout=settings.VLM_TIMEOUT,
    )
    r.raise_for_status()
    return (r.json().get("message") or {}).get("content", "").strip()


def _via_openai_compatible(image_bytes: bytes, prompt: str) -> str:
    if not settings.VLM_BASE_URL:
        raise ValueError("VLM_PROVIDER=openai-compatible ต้องตั้ง VLM_BASE_URL")
    headers = {"Content-Type": "application/json"}
    # VLM_API_KEY ว่าง = key เดียวกับที่ agent ใช้ (LLM_API_KEY) — DeepSeek vision อยู่บัญชีเดียวกัน
    key = settings.VLM_API_KEY or getattr(settings, "LLM_API_KEY", "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    r = requests.post(
        f"{settings.VLM_BASE_URL.rstrip('/')}/chat/completions",
        headers=headers,
        json={
            "model": settings.VLM_MODEL,
            "temperature": 0.1,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {
                        "url": f"data:image/png;base64,{_image_to_b64(image_bytes)}"}},
                ],
            }],
        },
        timeout=settings.VLM_TIMEOUT,
    )
    r.raise_for_status()
    choices = r.json().get("choices") or []
    return (choices[0].get("message", {}).get("content", "") if choices else "").strip()


_PROVIDERS = {
    "ollama": _via_ollama,
    "openai-compatible": _via_openai_compatible,
}


def describe_image(image_bytes: bytes, prompt: str = UI_CONTRACT_PROMPT) -> str:
    """รูป → UI contract ข้อความ · คืน "" เมื่อพัง (fail-open — อย่าให้รูปเสียหนึ่งรูปล้มทั้ง sync)"""
    provider = (settings.VLM_PROVIDER or "ollama").strip().lower()
    fn = _PROVIDERS.get(provider)
    if fn is None:
        logger.error(f"❌ Unknown VLM_PROVIDER '{provider}' — supported: {sorted(_PROVIDERS)}")
        return ""
    try:
        out = fn(_upscale_for_ocr(image_bytes), prompt)
        if not out:
            logger.warning("⚠️ VLM returned empty content")
        return out
    except Exception as e:
        logger.error(f"❌ VLM extraction failed ({provider}/{settings.VLM_MODEL}): {e}")
        return ""
