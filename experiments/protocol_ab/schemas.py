# -*- coding: utf-8 -*-
"""แปลง TOOL_SCHEMAS ของ Hephaestus เป็นรูป tools ของ OpenAI/DeepSeek

**ไม่สร้างรายการที่สอง** — อ่าน `agents.hephaestus.agent.TOOL_SCHEMAS` ตัวเดียวกับที่ system
prompt ใช้ประกาศเครื่องมือ เขียนรายการใหม่ไว้ที่นี่เมื่อไหร่ การทดลองจะกลายเป็นการเทียบ
"โมเดลกับเครื่องมือชุดหนึ่ง" กับ "โมเดลกับเครื่องมืออีกชุดหนึ่ง" ซึ่งตอบคำถามผิดข้อ
ดู [[feedback-second-list-drift]]

**ความยุติธรรมของการทดลอง — จุดที่ต้องระวังที่สุดในไฟล์นี้**
คำอธิบายเครื่องมือของจริงหลายตัว *สั่ง reference pattern ไว้ในตัวมันเอง*:
  write_file.content  : enum ["LAST_CODE_BLOCK"] + "Write content in Markdown above."
  edit_file           : "Put the NEW code in a Markdown block BEFORE this JSON."
ถ้ายกคำพวกนี้ไปให้แขน native ตรงๆ เท่ากับสั่งให้มันทำสิ่งที่เรากำลังทดลองว่าจะเลิกทำ —
แขน native จะแพ้เพราะคำสั่งที่ขัดกันเอง ไม่ใช่เพราะโปรโตคอลแพ้
จึงต้องเขียนใหม่ และ **ทุกการเขียนใหม่ถูกบันทึกไว้ใน REWRITES เพื่อให้ตรวจย้อนได้**
ว่าแขน native ได้เปรียบ/เสียเปรียบจากคำไหน ไม่ใช่เปลี่ยนเงียบๆ
"""
import re

# (regex, ข้อความแทน, เหตุผล) — ใช้กับคำอธิบายของแขน native เท่านั้น
#
# ⚠️ regex พวกนี้ต้องกว้างกว่าสตริงที่เคยเจอ ไม่ใช่เท่ากับมัน — ด่าน
# `evals/test_protocol_ab_harness.py` จับได้ว่ารอบแรกเขียนตามตัวอักษรของ `edit_file` เป๊ะๆ
# แล้ว `append_file` กับ `replace_function` ที่พูดเรื่องเดียวกันด้วยถ้อยคำต่างกันนิดเดียว
# หลุดไปถึงแขน native ทั้งคู่ · ตัวแก้ที่มองแคบเท่าของที่มันแก้ จะตาบอดจุดเดียวกัน
# ดู [[feedback-detector-must-outsee-parser]]
REWRITES = [
    (re.compile(r"Put the (?:NEW )?(?:code|content) in a Markdown block BEFORE this JSON\.?", re.I),
     "Pass it directly as the tool argument.",
     "คำสั่งเดิมบังคับ reference pattern ซึ่งเป็นตัวแปรที่ถูกทดลอง"),
    (re.compile(r"with the code in the Markdown block BEFORE this JSON", re.I),
     "with the code passed in the `new_code` argument",
     "คำสั่งเดิมบังคับ reference pattern (ถ้อยคำอีกแบบของเรื่องเดียวกัน)"),
    (re.compile(r"NO '(\w+)' arguments? (?:needed|required)\.?", re.I),
     r"The `\1` argument IS required in this mode.",
     "กลับข้างให้ตรงกับโปรโตคอล native"),
    (re.compile(r"NO '(\w+)' argument\.", re.I),
     r"The `\1` argument IS required in this mode.",
     "กลับข้างให้ตรงกับโปรโตคอล native (ไม่มีคำว่า needed)"),
    (re.compile(r"Must be exactly 'LAST_CODE_BLOCK'\.\s*Write content in Markdown above\.?", re.I),
     "The FULL file content, as a real JSON string.",
     "เดิมบังคับให้ส่ง sentinel แทนเนื้อจริง"),
    (re.compile(r"Write content in Markdown above\.?", re.I),
     "", "เศษของคำสั่ง reference pattern"),
    (re.compile(r"\bLAST_CODE_BLOCK\b"), "the actual content",
     "ชื่อ sentinel ไม่มีความหมายในโปรโตคอล native"),
]

_INT_ARGS = {"line_number", "start_line", "end_line", "timeout", "occurrence"}
_BOOL_ARGS = {"overwrite", "force", "dry_run"}

# เครื่องมือที่ต้องมี argument เพิ่มในโปรโตคอล native เพราะเดิมเนื้อหามาทาง markdown
NATIVE_EXTRA_ARGS = {
    "write_file": [],                      # content มีอยู่แล้วใน required
    "edit_file": ["replacement_text"],     # เดิมไม่มี arg นี้ โค้ดใหม่มาทาง markdown
    "append_file": ["content"],            # คำอธิบายเดิมบอกตรงๆ ว่า "NO 'content' argument needed"
    "replace_function": ["new_code"],
}


def _rewrite(text):
    """คืน (ข้อความใหม่, [เหตุผลที่ถูกใช้])"""
    used = []
    for rx, repl, why in REWRITES:
        if rx.search(text or ""):
            text = rx.sub(repl, text)
            used.append(why)
    return re.sub(r"\s{2,}", " ", (text or "")).strip(), used


def _arg_type(name, declared):
    if declared in ("integer", "boolean", "string"):
        return declared
    if name in _INT_ARGS:
        return "integer"
    if name in _BOOL_ARGS:
        return "boolean"
    return "string"


def native_tools(tool_schemas):
    """TOOL_SCHEMAS -> ([tool spec], [บันทึกการเขียนใหม่])

    ใช้ TOOL_SCHEMAS เป็นแหล่ง **ไม่ใช่ TOOLS registry** เพราะสิ่งที่แขน text-mode ถูกบอกว่า
    เรียกได้คือรายการใน TOOL_SCHEMAS (รวม `task_complete` ซึ่งเป็น action ปิดงาน ไม่ใช่ฟังก์ชัน
    ใน TOOLS) ถ้ากรองด้วย TOOLS แขน native จะไม่มีทางปิดงานเลย = เทียบกันไม่ได้
    """
    tools, log = [], []
    for name in sorted(tool_schemas):
        spec = tool_schemas[name] or {}
        args_schema = spec.get("args_schema") or {}
        req = list(spec.get("required") or [])
        opt = list(spec.get("optional") or [])
        if spec.get("file_path") and "file_path" not in req + opt:
            req.append("file_path")
        for extra in NATIVE_EXTRA_ARGS.get(name, []):
            if extra not in req + opt:
                req.append(extra)
                log.append("%s: +arg %s (native ต้องส่งเนื้อหาทาง argument)" % (name, extra))

        desc, used = _rewrite(spec.get("description") or "")
        for why in used:
            log.append("%s.description: %s" % (name, why))
        if not desc:
            desc = name

        props = {}
        for p in req + opt:
            a = args_schema.get(p) or {}
            pdesc, pused = _rewrite(a.get("description") or "")
            for why in pused:
                log.append("%s.%s: %s" % (name, p, why))
            props[p] = {"type": _arg_type(p, a.get("type"))}
            if pdesc:
                props[p]["description"] = pdesc
            # enum ที่บังคับ sentinel ต้องไม่ติดไปด้วย ไม่งั้น native ส่งโค้ดจริงไม่ได้เลย
            if a.get("enum") and "LAST_CODE_BLOCK" not in a["enum"]:
                props[p]["enum"] = a["enum"]
            elif a.get("enum"):
                log.append("%s.%s: ตัด enum ['LAST_CODE_BLOCK'] ออก (บล็อกเนื้อจริง)" % (name, p))

        tools.append({"type": "function",
                      "function": {"name": name, "description": desc,
                                   "parameters": {"type": "object", "properties": props,
                                                  "required": req}}})
    return tools, log


def ghost_names(tool_schemas, tools_registry):
    """ชื่อที่อยู่ข้างเดียว — รายงานไว้ ไม่เงียบ"""
    return (sorted(set(tool_schemas) - set(tools_registry)),
            sorted(set(tools_registry) - set(tool_schemas)))


def code_tools(tool_schemas):
    """ชื่อเครื่องมือที่ "รับเนื้อหา/โค้ด" เป็น argument

    ต้องรู้ชุดนี้เพราะการให้คะแนนรอบแรกผิด: มันบังคับว่าเทิร์นไหนที่ *รอบจริง* เคยส่งโค้ด
    เทิร์นนั้นต้องมีโค้ด แล้วตัดสิน FAIL เมื่อโมเดลเลือก read_file ก่อน ซึ่งเป็นการเดินที่ถูก
    การ replay ไม่ผูกมัดให้โมเดลเดินซ้ำรอยเดิม — "เดินคนละทาง" ไม่ใช่ "พัง"
    ⇒ ความต้องการโค้ดต้องมาจาก **action ที่โมเดลเลือกเอง** ไม่ใช่จากของที่ log เคยบันทึก
    """
    code_args = {"content", "replacement_text", "new_code", "code"}
    out = set()
    for name, spec in (tool_schemas or {}).items():
        spec = spec or {}
        names = set(spec.get("required") or []) | set(spec.get("optional") or [])
        names |= set((spec.get("args_schema") or {}).keys())
        names |= set(NATIVE_EXTRA_ARGS.get(name, []))
        if code_args & names:
            out.add(name)
    return out
