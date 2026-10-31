# -*- coding: utf-8 -*-
"""อ่าน log ของรอบงานจริง แล้วประกอบกลับเป็นบทสนทนาที่ยิงซ้ำได้

ทำไมต้อง replay ของจริง ไม่สร้าง prompt ใหม่: `tools/check_agent_protocol.py` เขียนขอบเขต
ตัวเองไว้แล้วว่ามัน **จำลองความพังของ SOB2-29 ไม่ได้** ลองสองรอบเขียวทั้งสองรอบ ทั้งที่
`deepseek-reasoner` ตัวเดียวกันทำรอบงานจริงพัง และมันเดาตัวแปรที่ยังไม่ถูกจำลองไว้ด้วย:
ประวัติยาวหลายสิบเทิร์นพร้อมผลลัพธ์เครื่องมือจริง · งานหลายขั้น · context ที่โตขึ้นเรื่อยๆ
แล้วบอกทางแก้ไว้ตรงๆ ว่า "ต้อง replay บทสนทนาจริงจาก log ของรอบที่พัง" ไฟล์นี้คือทางนั้น

รูปแบบที่ DualLogger เขียนไว้ต่อหนึ่งเทิร์น:

    🔄 Thinking (Step 18)...
    🤖 AI: <คำตอบเต็มของโมเดล — รวม markdown code block>
    🤖 Hephaestus: <สำเนาย่อสำหรับโชว์ ตัดด้วย ...>      ← ขอบล่างของบล็อกบน
    📦 Captured NEW code block (666 chars)                 ← ความยาวโค้ดจริง (ground truth)
    🔧 Executing: write_file
    📄 Result: <ผลเครื่องมือ — **ถูกตัดใน log**>

⚠️ ข้อจำกัดที่ต้องรู้ก่อนเชื่อผลลัพธ์ (เขียนไว้ตรงนี้ ไม่ใช่ใน README ที่ไม่มีใครเปิด):

  1. **ผลเครื่องมือใน log ถูกตัด** ประวัติที่ประกอบกลับได้จึงสั้นกว่าของจริง และมันสั้นลงใน
     มิติที่เป็นผู้ต้องสงสัยหลักพอดี (ขนาด context) ⇒ ตัวเลขที่ได้เป็น **ขอบล่าง** ของความพัง
     ไม่ใช่ค่าจริง · `history_chars` ที่รายงานออกมาจึงต้องอ่านเทียบกับขนาด log จริงเสมอ
  2. **system prompt ไม่อยู่ใน log** เราประกอบใหม่จาก skill files ของ "วันนี้" ซึ่งไม่ byte-identical
     กับรอบที่บันทึกไว้ · สำหรับการเทียบ A/B ไม่เป็นไรเพราะทั้งสองแขนใช้ตัวเดียวกัน แต่ห้ามอ้าง
     ว่านี่คือการทำซ้ำรอบประวัติศาสตร์
  3. **ไม่มี tool_call id จริง** ของ native arm จึงต้องสร้างใหม่ ไม่กระทบผล แต่ทำให้ไม่ใช่
     การ replay ระดับไบต์
"""
import os
import re

STEP_RE = re.compile(r"^🔄 Thinking \(Step (\d+)\)\.\.\.")
AI_RE = re.compile(r"^🤖 AI: ?(.*)$")
ECHO_RE = re.compile(r"^🤖 (?!AI:)\w+: ")
EXEC_RE = re.compile(r"^🔧 Executing: (\S+)")
RESULT_RE = re.compile(r"^📄 Result: ?(.*)$")
CODE_RE = re.compile(r"^📦 Captured NEW code block \((\d+) chars\)")
# บรรทัดที่ loop พิมพ์เอง ไม่ใช่ของโมเดลและไม่ใช่ของเครื่องมือ
NOISE = ("⚠️", "💉", "✨", "📝", "📦", "🔄", "🔧", "📄", "🤖")


class Turn:
    __slots__ = ("step", "assistant_text", "tool", "tool_result", "code_chars")

    def __init__(self, step):
        self.step = step
        self.assistant_text = ""
        self.tool = None
        self.tool_result = ""
        self.code_chars = None

    @property
    def carries_code(self):
        """เทิร์นนี้ส่งโค้ดด้วย reference pattern มั้ย (ตัวที่การทดลองนี้สนใจที่สุด)"""
        return "LAST_CODE_BLOCK" in self.assistant_text

    def __repr__(self):
        return "Turn(step=%s tool=%s code=%s chars=%d)" % (
            self.step, self.tool, self.code_chars, len(self.assistant_text))


def parse_log(path):
    """log หนึ่งไฟล์ -> [Turn] เรียงตามลำดับเทิร์น

    เก็บเฉพาะเทิร์นที่ "ครบ" (มีคำตอบของโมเดล) เทิร์นสุดท้ายที่ถูกตัดกลางเพราะรอบจบ/ถูกฆ่า
    จะไม่มีเครื่องมือ ซึ่งยังใช้ได้ — เราสนใจว่าโมเดลตอบอะไร ไม่ใช่ว่า loop ทำอะไรต่อ
    """
    turns, cur, mode = [], None, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\n")
            m = STEP_RE.match(line)
            if m:
                if cur is not None:
                    turns.append(cur)
                cur, mode = Turn(int(m.group(1))), None
                continue
            if cur is None:
                continue
            m = AI_RE.match(line)
            if m:
                mode = "ai"
                cur.assistant_text = m.group(1) + "\n"
                continue
            if ECHO_RE.match(line):          # สำเนาย่อ = ขอบล่างของบล็อก AI
                mode = None
                continue
            m = CODE_RE.match(line)
            if m:
                cur.code_chars = int(m.group(1))
                continue
            m = EXEC_RE.match(line)
            if m:
                cur.tool, mode = m.group(1), None
                continue
            m = RESULT_RE.match(line)
            if m:
                mode = "result"
                cur.tool_result = m.group(1) + "\n"
                continue
            if mode == "ai":
                cur.assistant_text += line + "\n"
            elif mode == "result" and not line.startswith(NOISE):
                cur.tool_result += line + "\n"
    if cur is not None:
        turns.append(cur)
    return [t for t in turns if t.assistant_text.strip()]


def build_history(turns, upto, system_prompt, user_task):
    """ประวัติที่โมเดลจะเห็น "ก่อน" เทิร์นที่ upto (0-based) — ไม่รวมคำตอบของเทิร์นนั้น

    คืน messages แบบ text-mode (ผลเครื่องมือเป็น role=user) ซึ่งเป็นรูปที่ loop จริงใช้
    แขน native จะแปลงรูปนี้เองใน run.py ไม่แปลงตรงนี้ เพื่อให้ "ประวัติเดียวกัน" พิสูจน์ได้
    ว่ามาจากแหล่งเดียว
    """
    msgs = [{"role": "system", "content": system_prompt},
            {"role": "user", "content": user_task}]
    for t in turns[:upto]:
        msgs.append({"role": "assistant", "content": t.assistant_text.strip()})
        if t.tool:
            msgs.append({"role": "user",
                         "content": "[TOOL RESULT: %s]\n%s" % (t.tool, t.tool_result.strip())})
    return msgs


def history_chars(msgs):
    return sum(len(m.get("content") or "") for m in msgs)


if __name__ == "__main__":
    import sys

    from core.utils import force_utf8_output

    force_utf8_output()
    for p in sys.argv[1:]:
        ts = parse_log(p)
        code = [t for t in ts if t.carries_code]
        print("%-56s turns=%-4d code-turns=%-4d tools=%d" % (
            os.path.basename(p), len(ts), len(code), len({t.tool for t in ts if t.tool})))


# ---------------------------------------------------------------------------
# ประวัติที่ "บันทึกไว้ตอนรันจริง" — ดีกว่าการประกอบจาก log ทุกทาง
# ---------------------------------------------------------------------------
def recorded_runs(history_dir=None):
    """ไฟล์ JSONL ที่ core/history_recorder.py เขียนไว้ เรียงใหม่ก่อน

    ต่างจาก parse_log() คนละชั้น: อันนั้นเดาประวัติจาก stdout ที่ **ผลเครื่องมือถูกตัด 73%**
    อันนี้คือ messages ที่ส่งออกไปจริงครบทุกตัวอักษร ⇒ ข้อจำกัดข้อ 1 ใน README หมดไปสำหรับ
    รอบที่ถูกบันทึก · ถ้ามีไฟล์ของรอบที่พังอยู่ ให้ใช้ทางนี้ ไม่ใช่ทาง parse_log
    """
    import glob
    if history_dir is None:
        from core.config import ENV_FILE
        history_dir = os.path.join(os.path.dirname(ENV_FILE), "logs", "history")
    files = glob.glob(os.path.join(history_dir, "*.jsonl"))
    return sorted(files, key=lambda p: os.path.getmtime(p), reverse=True)


def turns_from_recorded(path):
    """ไฟล์ที่บันทึกไว้ -> [(messages ที่ส่งจริง, คำตอบที่ได้)] พร้อม replay ตรงๆ

    ไม่ต้อง build_history() เพราะ messages คือของจริงอยู่แล้ว — การประกอบใหม่คือที่มาของ
    ความคลาดเคลื่อนทั้งหมดในวิธีเก่า
    """
    from core.history_recorder import load
    meta, calls = load(path)
    return meta, [(c["messages"], c.get("response") or "") for c in calls]
