# -*- coding: utf-8 -*-
"""SCRUM-53: cross-encoder reranker — จัดอันดับใหม่ด้วยการอ่านคู่ (คำถาม, ผู้สมัคร) จริงๆ

ทำไมต้องมี: bi-encoder (bge-m3) encode คำถามกับเนื้อหาแยกกัน — เคส margin บางที่เก็บมา 3 กรรม
ต่างวาระ (สตูล/DECO-6 แพ้ 4 ครั้ง, Positioning เบียดตั๋วเมื่อคำถามเป็นประโยคยาว, RIDER_CONTAIN
แพ้เพื่อนบ้านชื่อคล้าย) อาการเดียวกันหมด: ตัวถูกอยู่ใน candidates แต่แพ้อันดับด้วย margin บาง
cross-encoder อ่านคำถามกับผู้สมัคร "พร้อมกัน" จึงตัดสินความตรงเจตนาได้ละเอียดกว่า

ดีไซน์:
- model: BAAI/bge-reranker-v2-m3 (พี่น้อง bge-m3 — multilingual ไทย/อังกฤษเหมือน embedding)
- device: GPU (user เคาะ) — fallback CPU อัตโนมัติถ้า CUDA ไม่พร้อม
- fail-open ทุกทาง: โหลดไม่ได้/พัง = คืนลำดับเดิม ห้ามทำ retrieval ล่มเพราะของเสริม
- ปิดได้ด้วย env RERANKER_ENABLED=false (A/B หรือหนีปัญหาเฉพาะหน้าโดยไม่แตะโค้ด)

บทเรียน MCP ที่ต้องเคารพ (SCRUM-48): FastMCP รัน sync tool บนเธรด event loop และการโหลด DLL
ระหว่าง loop วิ่ง = ค้างทั้ง server ⇒ server ที่ใช้ reranker ต้อง import torch ที่ module level
(main thread ก่อน loop เกิด) — ไฟล์นี้จึงแยก "โหลดโมเดล" ออกมาให้เรียก preload ได้จากที่ปลอดภัย
"""
import logging
import os
import threading

logger = logging.getLogger("Reranker")

MODEL_NAME = os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")

_MODEL = None
_MODEL_LOCK = threading.Lock()
_MODEL_FAILED = False  # โหลดพังครั้งแรกแล้วจำไว้ — ไม่วนโหลดซ้ำทุก query


def is_enabled() -> bool:
    return os.environ.get("RERANKER_ENABLED", "true").strip().lower() not in ("false", "0", "no")


def _load_model():
    global _MODEL, _MODEL_FAILED
    if _MODEL is not None or _MODEL_FAILED:
        return _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None or _MODEL_FAILED:
            return _MODEL
        try:
            import torch
            from sentence_transformers import CrossEncoder

            device = "cuda" if torch.cuda.is_available() else "cpu"
            logger.info(f"🔃 Loading reranker {MODEL_NAME} on {device}...")
            _MODEL = CrossEncoder(MODEL_NAME, device=device, max_length=512)
            logger.info(f"✅ Reranker ready on {device}")
        except Exception as e:
            _MODEL_FAILED = True
            logger.error(f"❌ Reranker load failed (retrieval falls back to vector order): {e}")
    return _MODEL


def preload():
    """โหลดโมเดลล่วงหน้า — เรียกจากจุดที่ปลอดภัยต่อ DLL (module level ของ server / เธรด preload
    หลัง torch ถูก import บน main thread แล้ว) เพื่อไม่ให้ query แรกจ่ายค่าโหลด ~10 วิ"""
    if is_enabled():
        _load_model()


def rerank(question: str, candidates: list, top_k: int = None) -> list:
    """จัดอันดับ candidates ใหม่ตามความตรงกับคำถาม

    candidates: list ของ (payload, text) — payload คืออะไรก็ได้ (จะถูกคืนตามลำดับใหม่),
    text คือเนื้อที่ให้ cross-encoder อ่านเทียบกับคำถาม
    คืน: list ของ (payload, score) เรียงคะแนนมากไปน้อย — ถ้า reranker ใช้ไม่ได้
    คืนลำดับเดิมพร้อม score ไล่ลงเพื่อให้ caller ใช้ต่อได้โดยไม่ต้องเช็คสองแบบ
    """
    if not candidates:
        return []
    fallback = [(payload, float(len(candidates) - i))
                for i, (payload, _text) in enumerate(candidates)]
    if not is_enabled():
        return fallback[:top_k] if top_k else fallback

    model = _load_model()
    if model is None:
        return fallback[:top_k] if top_k else fallback

    try:
        # ตัด text กัน pair ยาวเกิน max_length จนเหลือแต่หัว — เอาช่วงต้นซึ่งเป็น summary/หัวข้อ
        pairs = [(question, (text or "")[:1500]) for _payload, text in candidates]
        scores = model.predict(pairs)
        ranked = sorted(zip((p for p, _t in candidates), (float(s) for s in scores)),
                        key=lambda x: x[1], reverse=True)
        return ranked[:top_k] if top_k else ranked
    except Exception as e:
        logger.error(f"❌ Rerank failed mid-flight (falling back to vector order): {e}")
        return fallback[:top_k] if top_k else fallback
