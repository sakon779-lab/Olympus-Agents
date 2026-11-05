# -*- coding: utf-8 -*-
"""SCRUM-54: รูปแนบใน Jira → UI contract chunk ใน KB

ชั้น no-model ทั้งไฟล์ — stub ทั้ง Jira และ VLM:
1. provider dispatch + fail-open ของ vlm_client
2. wiring: sync pipeline ต้อง "เรียกใช้" เส้นรูปจริง (บทเรียน DECO-24: เทสที่คุมแค่ helper
   แต่ไม่คุมผู้เรียก ปล่อย mutation ถอดสายหลุด)
3. chunk ที่ได้ต้องมีรูปแบบถูก: label ขึ้นต้น image, เนื้อมี 🔗 Reference
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import core.vlm_client as vlm

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


print("== provider dispatch ==")
called = {}


def fake_ollama(image_bytes, prompt):
    called["provider"] = "ollama"
    called["prompt"] = prompt
    return "- Button: 'จองเลย'"


def fake_oai(image_bytes, prompt):
    called["provider"] = "openai-compatible"
    return "- Button: 'Book now'"


orig = dict(vlm._PROVIDERS)
vlm._PROVIDERS["ollama"] = fake_ollama
vlm._PROVIDERS["openai-compatible"] = fake_oai
orig_provider = settings.VLM_PROVIDER
try:
    settings.VLM_PROVIDER = "ollama"
    out = vlm.describe_image(b"png-bytes")
    check("default routes to ollama", called.get("provider") == "ollama" and "จองเลย" in out)
    check("the UI-contract prompt is the one sent", "VERBATIM" in called.get("prompt", ""))

    settings.VLM_PROVIDER = "openai-compatible"
    out = vlm.describe_image(b"png-bytes")
    check("env flips the provider without code changes", called["provider"] == "openai-compatible")

    settings.VLM_PROVIDER = "no-such-provider"
    check("unknown provider -> empty string, not an exception", vlm.describe_image(b"x") == "")

    def boom(image_bytes, prompt):
        raise RuntimeError("model down")

    settings.VLM_PROVIDER = "ollama"
    vlm._PROVIDERS["ollama"] = boom
    check("provider crash -> empty string (fail-open)", vlm.describe_image(b"x") == "")
finally:
    vlm._PROVIDERS.clear()
    vlm._PROVIDERS.update(orig)
    settings.VLM_PROVIDER = orig_provider

print("== the sync pipeline actually walks the image path ==")
import core.tools.jira_ops as jira_ops
import core.media_ingest as media_ingest
from tools.sync_jira_pipeline import _image_contract_chunks

FAKE_ATT = [{"filename": "mockup-login.png", "content": b"fakepng",
             "attachment_url": "https://jira.example/rest/api/3/attachment/content/9001"}]
# 5 Nov 2026: the image path also records an Asset in the real KB — stub the writer (this eval
# once wrote a ZZVLM-1 Asset into Neo4j + kb_assets) and check what it would have written
assets = []
orig_store = media_ingest.store_asset
media_ingest.store_asset = lambda rec: assets.append(rec)

orig_get = jira_ops.get_issue_image_attachments
orig_desc = vlm.describe_image
seen = {}


def fake_get(issue_key):
    seen["issue"] = issue_key
    return FAKE_ATT, []


def fake_desc(image_bytes, prompt=vlm.UI_CONTRACT_PROMPT):
    seen["got_bytes"] = image_bytes
    return "- หน้า Login\n- Button: 'เข้าสู่ระบบ'\n- Error: \"อีเมลไม่ถูกต้อง\""


jira_ops.get_issue_image_attachments = fake_get
vlm.describe_image = fake_desc
try:
    chunks, warns = _image_contract_chunks("ZZVLM-1")
    check("pipeline fetches attachments for the right ticket", seen.get("issue") == "ZZVLM-1")
    check("image bytes reach the VLM", seen.get("got_bytes") == b"fakepng")
    check("one chunk per image", len(chunks) == 1 and warns == [])
    label, text = chunks[0]
    check("label carries the filename", label == "image mockup-login.png")
    check("chunk text keeps the extracted contract verbatim", "'เข้าสู่ระบบ'" in text)
    check("chunk cites the attachment as its reference",
          "🔗 Reference: https://jira.example/rest/api/3/attachment/content/9001" in text)
    check("chunk says it came from a VLM, not from the ticket text", "สกัดด้วย VLM" in text)
    check("the image is recorded as an Asset: sha256 id, kind image, the VLM model, the extracted text",
          len(assets) == 1 and assets[0]["id"] == media_ingest.sha256(b"fakepng") and assets[0]["kind"] == "image"
          and assets[0]["model"].startswith("vlm:") and "'เข้าสู่ระบบ'" in assets[0]["text"]
          and assets[0]["issue_key"] == "ZZVLM-1")

    # VLM คืนว่าง (อ่านรูปไม่ออก) — รูปถูกข้าม แต่ต้องมี warning บอก ไม่ใช่หายเงียบ
    vlm.describe_image = lambda b, prompt=None: ""
    chunks, warns = _image_contract_chunks("ZZVLM-1")
    check("unreadable image -> no chunk, but a visible warning",
          chunks == [] and any("ไม่สำเร็จ" in w for w in warns))

    # เส้นรูปพังทั้งเส้น — sync ต้องเดินต่อ พร้อม warning (ไม่ raise)
    jira_ops.get_issue_image_attachments = lambda k: (_ for _ in ()).throw(RuntimeError("jira down"))
    chunks, warns = _image_contract_chunks("ZZVLM-1")
    check("a broken image path cannot break the ticket sync — and says so",
          chunks == [] and len(warns) == 1)

    # เพดานที่ชนต้องไหลขึ้นมาจากขาโหลด (jira_ops ส่ง warnings มา ผู้เรียกต้องไม่กลืน)
    jira_ops.get_issue_image_attachments = lambda k: ([], ["ข้ามรูป big.png (12.0MB) เกินเพดาน 10MB (ปรับได้ที่ VLM_MAX_IMAGE_MB ใน .env)"])
    chunks, warns = _image_contract_chunks("ZZVLM-1")
    check("cap warnings from the loader survive to the caller",
          any("VLM_MAX_IMAGE_MB" in w for w in warns))
finally:
    jira_ops.get_issue_image_attachments = orig_get
    vlm.describe_image = orig_desc
    media_ingest.store_asset = orig_store

print("== small images are upscaled before the model sees them ==")
import io as _io

from PIL import Image

from core.vlm_client import MIN_SIDE_PX, _upscale_for_ocr


def _png(w, h):
    b = _io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, format="PNG")
    return b.getvalue()


small = _upscale_for_ocr(_png(600, 400))
up = Image.open(_io.BytesIO(small))
check("600x400 mockup is upscaled so its short side reaches the OCR floor",
      min(up.size) >= MIN_SIDE_PX)
big_bytes = _png(1600, 1300)
check("an already-large image passes through untouched",
      _upscale_for_ocr(big_bytes) == big_bytes)
check("garbage bytes fall through to the original (fail-open)",
      _upscale_for_ocr(b"not-an-image") == b"not-an-image")

# wiring: describe_image ต้องส่งรูปผ่าน upscale ก่อนถึง provider (บทเรียน DECO-24 อีกครั้ง)
got = {}
vlm._PROVIDERS["ollama"] = lambda image_bytes, prompt: got.update(n=len(image_bytes)) or "x"
settings.VLM_PROVIDER = "ollama"
try:
    tiny = _png(300, 200)
    vlm.describe_image(tiny)
    check("describe_image hands the provider the UPSCALED bytes, not the original",
          got.get("n", 0) > len(tiny))
finally:
    vlm._PROVIDERS.clear()
    vlm._PROVIDERS.update(orig)
    settings.VLM_PROVIDER = orig_provider

print("== caps are configurable and warnings name the env var (user's ask) ==")
check("caps read from settings, not constants",
      settings.VLM_MAX_IMAGE_MB == 10 and settings.VLM_MAX_IMAGES_PER_TICKET == 10)

# ยิงของจริงระดับฟังก์ชัน jira_ops โดย stub แค่ HTTP: 7 รูป (1 รูปใหญ่เกิน) → เพดานทั้งสอง
# ต้องทำงานและ warning ต้องเอ่ยชื่อ env ทั้งคู่
import core.tools.jira_ops as jo

FAKE_LIST = {"fields": {"attachment": (
    [{"id": str(i), "filename": f"m{i}.png", "mimeType": "image/png", "size": 1000,
      "content": f"https://jira.example/att/{i}"} for i in range(12)])}}

orig_api = jo._jira_api
orig_req = jo.requests.get


class FakeResp:
    content = b"img"

    def raise_for_status(self):
        pass


jo._jira_api = lambda m, u, payload=None: (200, FAKE_LIST)
jo.requests.get = lambda url, auth=None, timeout=60: FakeResp()
try:
    imgs, warns = jo.get_issue_image_attachments("ZZVLM-2")
    check("count cap enforced from settings", len(imgs) == settings.VLM_MAX_IMAGES_PER_TICKET)
    check("count warning names VLM_MAX_IMAGES_PER_TICKET",
          any("VLM_MAX_IMAGES_PER_TICKET" in w for w in warns))
    # ทดสอบเพดานขนาดแยกด้วยรูปเดียวที่ใหญ่เกิน
    small = {"fields": {"attachment": [
        {"id": "9", "filename": "huge.png", "mimeType": "image/png",
         "size": 12 * 1024 * 1024, "content": "https://jira.example/att/9"}]}}
    jo._jira_api = lambda m, u, payload=None: (200, small)
    imgs, warns = jo.get_issue_image_attachments("ZZVLM-3")
    check("size cap enforced from settings", imgs == [])
    check("size warning names VLM_MAX_IMAGE_MB and shows the size",
          any("VLM_MAX_IMAGE_MB" in w and "12.0MB" in w for w in warns))
finally:
    jo._jira_api = orig_api
    jo.requests.get = orig_req

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
