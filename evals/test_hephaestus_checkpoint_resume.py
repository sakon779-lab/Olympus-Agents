# -*- coding: utf-8 -*-
"""รอบที่หยุดเพราะเหตุภายนอก ต้องกลับมาทำต่อที่เทิร์นเดิม ไม่ใช่เริ่มใหม่

ทำไมมีไฟล์นี้ (1 พ.ย. 2026): user ตัดสินให้ pilot LangGraph ที่ Hephaestus เพื่อให้ "งานที่ทำได้
50%" กลับมาทำต่อได้หลังถูก block/ตัด โดยไม่ต้องอ่านไฟล์ซ้ำ ไม่ต้องคิดใหม่ — ครึ่ง artifact
(branch) ปิดไปแล้วใน test_workspace_resume.py นี่คือครึ่งบทสนทนา

ด่านนี้ยิง loop ตัวจริง (run_hephaestus_task) ผ่าน LLM ปลอมและเครื่องมือปลอม ไม่แตะโมเดล
ไม่แตะ repo จริง และถามสิ่งที่ตอบได้ด้วยพฤติกรรมเท่านั้น:
  1. รอบที่ LLM ล้ม (LLMQueryError) ต้องจบแบบ "halted" และมี checkpoint ที่เทิร์นนั้น
  2. resume: LLM call แรกของรอบใหม่ต้องเห็น history เดิม (ผลเครื่องมือจากรอบก่อน) และ
     นับเทิร์นต่อจากเดิม — เครื่องมือที่รันไปแล้วต้องไม่ถูกรันซ้ำ
  3. รอบที่จบเพราะ "determined" (เช่น ไม่มี action 3 เทิร์น) ห้าม resume — บริบทเดิมพาไป
     ทางตันเดิม
  4. resume job ที่ไม่มี checkpoint = เริ่มใหม่ตามปกติ ไม่พัง
  5. LOOP_CHECKPOINT=0 → รันได้เหมือนเดิม ไม่สร้างไฟล์ และ resume ถูกปฏิเสธอย่างมีเหตุผล
  6. ตัว counter ข้ามรอบ (no_action_turns) ต้องถูกเก็บจริง ไม่ใช่แค่ history
"""
import contextlib
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

CKPT_DIR = tempfile.mkdtemp(prefix="heph_ckpt_")
os.environ["CHECKPOINT_DIR"] = CKPT_DIR
os.environ.pop("LOOP_CHECKPOINT", None)
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
import agents.hephaestus.agent as ha  # noqa: E402
from core.llm_client import LLMQueryError  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


ws = tempfile.mkdtemp(prefix="heph_ws_")
os.makedirs(os.path.join(ws, "src"))
io.open(os.path.join(ws, "src", "main.py"), "w", encoding="utf-8").write("MAGIC_MARKER_42 = 1\n")

SENT = []          # history ที่ LLM ปลอมเห็น ต่อ call
TOOL_CALLS = []    # เครื่องมือที่ loop รันจริง


def make_llm(replies):
    def fake(messages, **kw):
        SENT.append([dict(m) for m in messages])
        r = replies[min(len(SENT) - 1 - fake.base, len(replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r
    fake.base = len(SENT)
    return fake


orig_llm = ha.query_qwen_with_retry
orig_exec = ha.execute_tool_dynamic
orig_ws = settings.__class__.AGENT_WORKSPACE


def fake_exec(tool_name, args):
    TOOL_CALLS.append(tool_name)
    return orig_exec(tool_name, args)


LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "hephaestus")


def _log_sizes(job_id):
    import glob
    # agent_log_path ตัด job id เหลือ 8 ตัวอักษรในชื่อไฟล์
    return {p: os.path.getsize(p) for p in glob.glob(os.path.join(LOG_DIR, "*_%s.log" % job_id[:8]))}


def run(task, replies, **kw):
    # DualLogger ของ loop เป็น singleton ที่ tee ลงไฟล์ log + terminal จริง — redirect_stdout
    # จับไม่ได้ จึงอ่านสิ่งที่รอบนี้เขียน "เพิ่ม" ลงไฟล์ log ของ job แทน (เฉพาะส่วนใหม่)
    before = _log_sizes(kw.get("job_id"))
    buf = io.StringIO()
    try:
        ha.query_qwen_with_retry = make_llm(replies)
        ha.execute_tool_dynamic = fake_exec
        settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
        with contextlib.redirect_stdout(buf):
            res = ha.run_hephaestus_task(task, **kw)
    finally:
        ha.query_qwen_with_retry = orig_llm
        ha.execute_tool_dynamic = orig_exec
        settings.__class__.AGENT_WORKSPACE = orig_ws
    out = buf.getvalue()
    for p in _log_sizes(kw.get("job_id")):
        with io.open(p, encoding="utf-8", errors="replace") as f:
            f.seek(before.get(p, 0))
            out += f.read()
    return res, out


READ = '{"action": "read_file", "args": {"file_path": "src/main.py"}}'
LIST = '{"action": "list_files", "args": {"path": "src"}}'

# ---------------------------------------------------------------- 1. ล้มกลางทาง → halted + checkpoint
print("\n== 1. LLM ล้มที่เทิร์น 2 → รอบ halted และมี checkpoint ของเทิร์น 1 ==")
res1, out1 = run("Implement TEST-1", [READ, LLMQueryError("boom")], job_id="job_resume_1", max_steps=6)
check("ผลลัพธ์ None เหมือนเดิม (loop เดิมก็ return None ตรงนี้)", res1 is None, res1)
check("log บอกว่า HALTED และบอกวิธี resume", "⏸️ HALTED" in out1 and "resume=True" in out1, out1[-400:])
check("เทิร์น 1 รัน read_file จริงหนึ่งครั้ง", TOOL_CALLS == ["read_file"], TOOL_CALLS)
check("ไฟล์ checkpoint ถูกสร้าง", os.path.exists(os.path.join(CKPT_DIR, "hephaestus.sqlite")))
saved = ha.checkpoint_state("job_resume_1")
check("state ที่เก็บ: step=1 (เทิร์น 1 จบ เทิร์น 2 ล้ม)", saved.get("step") == 1, saved.get("step"))
check("state ที่เก็บ: halted มีเหตุผล", "LLM query failed" in str(saved.get("halted")), saved.get("halted"))
check("state ที่เก็บ: history มีผล read_file (MAGIC_MARKER_42)",
      any("MAGIC_MARKER_42" in str(m.get("content")) for m in saved.get("history", [])))
check("state ที่เก็บ: ไม่ done", not saved.get("done"))

# ---------------------------------------------------------------- 2. resume ต่อที่เทิร์นเดิม
print("\n== 2. resume: เห็น history เดิม นับเทิร์นต่อ ไม่รันเครื่องมือซ้ำ ==")
n_sent_before = len(SENT)
TOOL_CALLS.clear()
res2, out2 = run("Implement TEST-1", [LIST, LLMQueryError("boom2")],
                 job_id="job_resume_1", max_steps=6, resume=True)
first = SENT[n_sent_before] if len(SENT) > n_sent_before else []
check("log บอกว่า RESUMING ที่ step 2", "RESUMING job job_resume_1 at step 2" in out2, out2[:600])
check("LLM call แรกหลัง resume เห็นผล read_file ของรอบก่อนใน history",
      any("MAGIC_MARKER_42" in str(m.get("content")) for m in first))
check("…และเห็นคำตอบ assistant ของรอบก่อน (read_file JSON)",
      any(m.get("role") == "assistant" and "read_file" in str(m.get("content")) for m in first))
check("พิมพ์ Thinking (Step 2) ไม่ใช่ Step 1", "Thinking (Step 2)" in out2 and "Thinking (Step 1)" not in out2)
check("read_file ไม่ถูกรันซ้ำ — รอบนี้รันแค่ list_files", TOOL_CALLS == ["list_files"], TOOL_CALLS)
saved2 = ha.checkpoint_state("job_resume_1")
check("checkpoint เดินหน้า: step=2 halted อีกครั้ง", saved2.get("step") == 2 and saved2.get("halted"), saved2.get("step"))

# ---------------------------------------------------------------- 6. counter ข้ามรอบ
print("\n== 6. counter ที่ไม่ใช่ history ต้องข้ามรอบได้ (no_action_turns) ==")
TOOL_CALLS.clear()
res3, out3 = run("Implement TEST-2", ["just prose, no action", "still prose", LLMQueryError("cut")],
                 job_id="job_counter", max_steps=10)
s3 = ha.checkpoint_state("job_counter")
check("หลัง 2 เทิร์นไร้ action แล้วโดนตัด: no_action_turns=2 ถูกเก็บ", s3.get("no_action_turns") == 2, s3.get("no_action_turns"))
res3b, out3b = run("Implement TEST-2", ["more prose"], job_id="job_counter", max_steps=10, resume=True)
check("resume แล้วเทิร์นไร้ action ที่ 3 → Stalled ทันที (counter ต่อจาก 2 ไม่ใช่เริ่ม 0)",
      isinstance(res3b, str) and "Stalled: 3 consecutive" in res3b, res3b)

# ---------------------------------------------------------------- 3. determined ห้าม resume
print("\n== 3. รอบที่จบเพราะ determined ห้าม resume ==")
s4 = ha.checkpoint_state("job_counter")
check("checkpoint ของรอบนั้น done=True", s4.get("done") is True)
res4, out4 = run("Implement TEST-2", [READ], job_id="job_counter", max_steps=10, resume=True)
check("resume ถูกปฏิเสธพร้อมคำตัดสินเดิม", isinstance(res4, str) and "Cannot resume" in res4 and "Stalled" in res4, res4)
check("…และไม่เรียก LLM เลย", "Thinking (Step" not in out4, out4[-300:])

# ---------------------------------------------------------------- 4. resume ที่ไม่มี checkpoint
print("\n== 4. resume job ที่ไม่มี checkpoint = เริ่มใหม่ ไม่พัง ==")
TOOL_CALLS.clear()
res5, out5 = run("Implement TEST-3", [READ, LLMQueryError("x")], job_id="job_nothing", max_steps=6, resume=True)
check("เริ่มใหม่ตามปกติ (Step 1, read_file รัน)", "Thinking (Step 1)" in out5 and TOOL_CALLS == ["read_file"], TOOL_CALLS)
check("log บอกว่าไม่มี checkpoint", "no checkpoint for job job_nothing" in out5)

# ---------------------------------------------------------------- 5. ปิด checkpoint
print("\n== 5. LOOP_CHECKPOINT=0 ==")
os.environ["LOOP_CHECKPOINT"] = "0"
try:
    TOOL_CALLS.clear()
    res6, out6 = run("Implement TEST-4", [READ, LLMQueryError("x")], job_id="job_off", max_steps=6)
    check("รันได้เหมือนเดิม", TOOL_CALLS == ["read_file"] and "HALTED" in out6)
    check("ไม่มี state ของ job นี้", ha.checkpoint_state("job_off") == {})
    res7, out7 = run("Implement TEST-4", [READ], job_id="job_off", max_steps=6, resume=True)
    check("resume ถูกปฏิเสธอย่างมีเหตุผล", isinstance(res7, str) and "checkpointing is disabled" in res7, res7)
finally:
    os.environ.pop("LOOP_CHECKPOINT", None)

print("\n%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
