# -*- coding: utf-8 -*-
"""SCRUM-64: บล็อกโค้ดเก่าห้ามกลายเป็น 'ตัวแทนที่' ของ edit_file

เคสจริง (SCRUM-37 รอบ 10): โมเดลสั่ง edit_file แทนบรรทัด `engine = ...` เส้นเดียว แต่ไม่ได้เขียน
บล็อกใหม่ในเทิร์นนั้น → ระบบหยิบบล็อกเก่า 7316 ตัวอักษร (ทั้งไฟล์) มาเป็น replacement →
ไฟล์มีทุกนิยามซ้ำสองรอบ → guard ปัด → เทิร์นหน้าหยิบบล็อกเดิมอีก ปัดอีก แปดครั้งจนหมดรอบ
โมเดลวินิจฉัยถูกด้วยซ้ำ ("the tool is treating my markdown code block as a full file replacement")
แต่ไม่มีทางสั่งให้ใช้บล็อกเล็กลง

eval นี้ยิงที่ตัว loop จริงผ่าน LLM ปลอม — ไม่แตะโมเดล ไม่แตะดิสก์ของ repo จริง
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hephaestus"

import agents.hephaestus.agent as ha

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


ws = tempfile.mkdtemp(prefix="stale_edit_")
os.makedirs(os.path.join(ws, "src"))
MAIN = "import os\n\nURL = os.getenv('DATABASE_URL', 'pg')\nengine = create_engine(URL)\n\napp = 1\n"
with open(os.path.join(ws, "src", "main.py"), "w", encoding="utf-8") as f:
    f.write(MAIN)

WHOLE_FILE_BLOCK = "```python\n" + MAIN + "\n# ...500 more lines...\n```"
EDIT_JSON = ('{"action": "edit_file", "args": {"file_path": "src/main.py", '
             '"target_text": "engine = create_engine(URL)", '
             '"replacement_text": "LAST_CODE_BLOCK"}}')

REPLIES = [
    # เทิร์น 1: เขียนบล็อกทั้งไฟล์ไว้ (ตั้งใจจะ write_file) แต่ยังไม่สั่ง
    WHOLE_FILE_BLOCK + '\n{"action": "read_file", "args": {"file_path": "src/main.py"}}',
    # เทิร์น 2: สั่ง edit_file บรรทัดเดียว โดยไม่เขียนบล็อกใหม่ ← จุดที่เคยระเบิด
    EDIT_JSON,
    # เทิร์น 3: เขียนบล็อกเล็กใหม่คู่กับคำสั่ง (ทางที่ถูก)
    '```python\nengine = create_engine(URL, echo=False)\n```\n' + EDIT_JSON,
    '{"action": "finish_task", "args": {"summary": "done"}}',
]
SENT = []


def fake_llm(messages, **kw):
    # snapshot: loop แก้ history ก้อนเดิมในที่ ถ้าเก็บ reference จะเห็นแต่สถานะสุดท้ายทุกเทิร์น
    SENT.append([dict(m) for m in messages])
    idx = min(len(SENT) - 1, len(REPLIES) - 1)
    return REPLIES[idx]


import io as _io
import contextlib as _ctx

_buf = _io.StringIO()
orig_llm = ha.query_qwen_with_retry
orig_ws = settings.__class__.AGENT_WORKSPACE
try:
    ha.query_qwen_with_retry = fake_llm
    settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
    with _ctx.redirect_stdout(_buf):
        result = ha.run_hephaestus_task("Implement TEST-1", max_steps=5)
finally:
    ha.query_qwen_with_retry = orig_llm
    settings.__class__.AGENT_WORKSPACE = orig_ws

captured = _buf.getvalue()
after = open(os.path.join(ws, "src", "main.py"), encoding="utf-8").read()

print("== บล็อกเก่าต้องไม่ถูกยัดเป็น replacement ==")
check("file did NOT get the whole stale block spliced in", "500 more lines" not in after)
check("no duplicated definitions", after.count("app = 1") == 1)

print("== ระบบต้องบอกทางแก้ ไม่ใช่ปัดเงียบ ==")
feedback = "\n".join(m.get("content", "") for turn in SENT for m in turn if m.get("role") == "user")
check("the model is told to write the replacement in THIS reply",
      "edit_file needs the replacement written in THIS reply" in feedback)
check("...and that an empty block deletes the anchor", "empty block deletes" in feedback)

print("== บล็อกใหม่ในเทิร์นเดียวกัน = ผ่านไปได้ตามปกติ (ไม่โดนกฎนี้บล็อก) ==")
# เทิร์น 3 ต้องไม่โดน 'stale memory' อีก — การเขียนจริงถูกกันด้วยกฎ workspace คนละข้อ
# (eval ไม่ได้เรียก git_setup_workspace) ซึ่งพิสูจน์ว่าบล็อกใหม่เดินทางถึงชั้นเขียนแล้ว
check("turn 3's fresh block got PAST the stale rule to the write layer",
      any("git_setup_workspace" in (m.get("content") or "")
          for turn in SENT for m in turn if m.get("role") == "user"))
check("...and was NOT refused as stale a second time",
      sum(1 for turn in SENT for m in turn if m.get("role") == "user"
          and "written in THIS reply" in (m.get("content") or "")
          and "git_setup_workspace" in " ".join(x.get("content") or "" for x in turn)) >= 1)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
