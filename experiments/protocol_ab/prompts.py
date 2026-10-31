# -*- coding: utf-8 -*-
"""สร้าง system prompt ของสองแขนจากตัวเดียวกัน แล้วบันทึกว่าตัดอะไรออก

หัวใจของความยุติธรรม: **กฎธุรกิจต้องเหมือนกันทั้งสองแขน เปลี่ยนแค่โปรโตคอลการส่งคำสั่ง**
prompt จริงของ Hephaestus ยาว 43,450 ตัวอักษร แบ่งเป็น 19 ส่วนด้วยหัว `*** ... ***`
ส่วนที่เป็น "วิธีพูดกับ loop" (text-mode) ถูกตัดออกในแขน native · ส่วนที่เป็น "กฎของงาน"
(สถาปัตยกรรม เทส docker ฐานข้อมูล schema) **ไม่แตะเลย** เพราะถ้าแตะ เราจะวัดสองอย่างพร้อมกัน
แล้วแยกไม่ออกว่าผลที่เห็นมาจากโปรโตคอลหรือมาจากกฎที่หายไป

ส่วนที่ตัด (ทั้งส่วนคือโปรโตคอล text-mode ล้วน):
  SAFE CONTENT WRITING PROTOCOL · DATA TRANSMISSION PROTOCOL (REFERENCE PATTERN)
  JSON SAFETY PROTOCOL · TOOL SIGNATURES · FINAL INSTRUCTIONS (OUTPUT FORMAT)

ส่วนที่ **เก็บไว้แต่ลบคำสั่ง reference pattern ในตัวมัน** (ปนกฎจริงอยู่ ตัดทิ้งทั้งก้อนไม่ได้):
  FILE EDITING & OPERATIONS PROTOCOL  ← ใช้ REWRITES จาก schemas.py ตัวเดียวกัน

ส่วนที่เก็บไว้ทั้งดุ้นโดยตั้งใจ:
  SUPER STRICT ATOMICITY — "หนึ่ง action ต่อหนึ่งเทิร์น" เป็นข้อจำกัดของ **loop** ไม่ใช่ของ
  text-mode แขน native ก็ต้องเคารพข้อนี้เหมือนกัน (loop ประมวลผลครั้งละหนึ่ง) ตัดออกคือให้
  แขน native ได้เปรียบแบบที่ใช้งานจริงไม่ได้
"""
import re

from experiments.protocol_ab.schemas import REWRITES

SECTION_RE = re.compile(r"^\*\*\*.*\*\*\*\s*$", re.M)

DROP = [
    "SAFE CONTENT WRITING PROTOCOL",
    'DATA TRANSMISSION PROTOCOL (THE "REFERENCE PATTERN")',
    "JSON SAFETY PROTOCOL",
    "TOOL SIGNATURES",
    "FINAL INSTRUCTIONS",
]

NATIVE_PROTOCOL = """
*** 🛠️ TOOL CALLING PROTOCOL ***
You call tools through the API's native tool-calling interface. The tool schemas are supplied
to you by the API — do NOT print JSON, do NOT wrap anything in a markdown fence, and do NOT
use any sentinel placeholder for content: file content and code go directly into the tool
arguments as real strings.
Exactly ONE tool call per turn. Wait for its result before the next call.
Put any brief reasoning in the message content; put the action in the tool call.
"""


def split_sections(prompt):
    """[(หัวข้อ, เนื้อรวมหัว)] — ส่วนแรกคือ preamble ก่อนหัวแรก (หัวข้อ = None)"""
    marks = list(SECTION_RE.finditer(prompt))
    out = []
    if not marks:
        return [(None, prompt)]
    if marks[0].start() > 0:
        out.append((None, prompt[:marks[0].start()]))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(prompt)
        out.append((m.group(0).strip(), prompt[m.start():end]))
    return out


def _should_drop(title):
    return any(key in title for key in DROP) if title else False


def native_prompt(text_prompt):
    """คืน (prompt ของแขน native, บันทึกการเปลี่ยน)"""
    kept, log = [], []
    for title, body in split_sections(text_prompt):
        if _should_drop(title):
            log.append("DROP  %-62s (-%d chars)" % (title[:62], len(body)))
            continue
        new = body
        for rx, repl, why in REWRITES:
            if rx.search(new):
                new = rx.sub(repl, new)
                log.append("EDIT  %-62s %s" % ((title or "(preamble)")[:62], why))
        kept.append(new)
    out = "".join(kept) + NATIVE_PROTOCOL
    log.append("ADD   TOOL CALLING PROTOCOL (+%d chars)" % len(NATIVE_PROTOCOL))
    return out, log


def assert_business_rules_intact(text_prompt, native, sections=("ARCHITECTURE", "DOCKER",
                                                               "DATABASE TESTING", "SCHEMA CHANGES",
                                                               "TROUBLESHOOTING", "WORKFLOW",
                                                               "TECHNICAL CONSTRAINTS",
                                                               "ATOMICITY")):
    """กฎธุรกิจต้องอยู่ครบในแขน native — ถ้าหลุด การทดลองวัดสองอย่างพร้อมกันแล้วแยกไม่ออก

    คืนรายการส่วนที่หาย ([] = ครบ)
    """
    missing = []
    for title, body in split_sections(text_prompt):
        if not title or not any(k in title for k in sections):
            continue
        # เทียบด้วยเนื้อ 400 ตัวอักษรกลางส่วน กันการเทียบด้วยหัวข้อซึ่งพิสูจน์แค่ว่าหัวยังอยู่
        core = body[len(title):len(title) + 400].strip()
        if core and core not in native:
            missing.append(title)
    return missing
