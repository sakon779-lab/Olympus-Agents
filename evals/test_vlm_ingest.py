# -*- coding: utf-8 -*-
"""SCRUM-54: รูปแนบใน Jira → UI contract chunk ใน KB

ชั้น no-model ทั้งไฟล์ — stub ทั้ง Jira และ VLM:
1. provider dispatch + fail-open ของ vlm_client
2. wiring: sync pipeline ต้อง "เรียกใช้" เส้นรูปจริง (บทเรียน DECO-24: เทสที่คุมแค่ helper
   แต่ไม่คุมผู้เรียก ปล่อย mutation ถอดสายหลุด)
3. chunk ที่ได้ต้องมีรูปแบบถูก: label ขึ้นต้น image, เนื้อมี 🔗 Reference
"""
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")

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
from tools.sync_jira_pipeline import _image_contract_chunks

FAKE_ATT = [{"filename": "mockup-login.png", "content": b"fakepng",
             "attachment_url": "https://jira.example/rest/api/3/attachment/content/9001"}]

orig_get = jira_ops.get_issue_image_attachments
orig_desc = vlm.describe_image
seen = {}


def fake_get(issue_key, max_images=5):
    seen["issue"] = issue_key
    return FAKE_ATT


def fake_desc(image_bytes, prompt=vlm.UI_CONTRACT_PROMPT):
    seen["got_bytes"] = image_bytes
    return "- หน้า Login\n- Button: 'เข้าสู่ระบบ'\n- Error: \"อีเมลไม่ถูกต้อง\""


jira_ops.get_issue_image_attachments = fake_get
vlm.describe_image = fake_desc
try:
    chunks = _image_contract_chunks("ZZVLM-1")
    check("pipeline fetches attachments for the right ticket", seen.get("issue") == "ZZVLM-1")
    check("image bytes reach the VLM", seen.get("got_bytes") == b"fakepng")
    check("one chunk per image", len(chunks) == 1)
    label, text = chunks[0]
    check("label carries the filename", label == "image mockup-login.png")
    check("chunk text keeps the extracted contract verbatim", "'เข้าสู่ระบบ'" in text)
    check("chunk cites the attachment as its reference",
          "🔗 Reference: https://jira.example/rest/api/3/attachment/content/9001" in text)
    check("chunk says it came from a VLM, not from the ticket text", "สกัดด้วย VLM" in text)

    # VLM คืนว่าง (อ่านรูปไม่ออก) — รูปนั้นถูกข้าม ไม่ใช่ chunk ว่างเข้า KB
    vlm.describe_image = lambda b, prompt=None: ""
    check("unreadable image -> no chunk at all", _image_contract_chunks("ZZVLM-1") == [])

    # เส้นรูปพังทั้งเส้น — sync ต้องเดินต่อ (คืน [] ไม่ raise)
    jira_ops.get_issue_image_attachments = lambda k, max_images=5: (_ for _ in ()).throw(RuntimeError("jira down"))
    check("a broken image path cannot break the ticket sync", _image_contract_chunks("ZZVLM-1") == [])
finally:
    jira_ops.get_issue_image_attachments = orig_get
    vlm.describe_image = orig_desc

print("== size guard on attachments ==")
from core.tools.jira_ops import MAX_ATTACHMENT_BYTES

check("attachment cap is 10MB", MAX_ATTACHMENT_BYTES == 10 * 1024 * 1024)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
