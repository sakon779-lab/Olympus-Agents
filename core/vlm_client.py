# -*- coding: utf-8 -*-
"""SCRUM-54: VLM client — อ่านรูป (UI mockup/screenshot) เป็นข้อความ UI contract

ดีไซน์ provider-agnostic ตามที่ user เคาะ: default รัน Qwen2.5-VL บน Ollama เครื่องตัวเอง
(ของ confidential ไม่ออกนอกเครื่อง) แต่สลับไปโมเดลข้างนอกได้ด้วย .env ล้วนๆ:

    VLM_PROVIDER=openai-compatible
    VLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
    VLM_MODEL=gemini-2.0-flash
    VLM_API_KEY=...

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
5. Numbers shown: prices, counts, limits — exactly as displayed
Do NOT invent controls you cannot see. If part of the image is unreadable, say so.
Output as a compact bullet list, no preamble."""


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
    if settings.VLM_API_KEY:
        headers["Authorization"] = f"Bearer {settings.VLM_API_KEY}"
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
        out = fn(image_bytes, prompt)
        if not out:
            logger.warning("⚠️ VLM returned empty content")
        return out
    except Exception as e:
        logger.error(f"❌ VLM extraction failed ({provider}/{settings.VLM_MODEL}): {e}")
        return ""
