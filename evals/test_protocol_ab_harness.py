# -*- coding: utf-8 -*-
"""No-LLM eval: harness ของการทดลอง protocol A/B ต้องยังยุติธรรมและยังอ่าน log ออก

การทดลองที่ใช้ตัดสินสถาปัตยกรรมต้องมีด่านของตัวเอง ไม่งั้นมันเน่าเงียบๆ แล้วเราจะตัดสินใจ
จากตัวเลขที่ผิด · ด่านนี้คุมสามอย่างที่ **พังมาแล้วจริงตอนสร้าง (31 ต.ค. 2026)**:

1. **การให้คะแนนบังคับโค้ดจาก log ไม่ใช่จาก action ที่โมเดลเลือก** รอบแรกได้ผล text 17% vs
   native 0% ซึ่งดูเด็ดขาดและไม่มีความหมายเลย — โมเดลตอบ `read_file` ที่ถูกต้อง แต่ถูกนับ FAIL
   เพราะรอบจริงเขียนไฟล์ในเทิร์นนั้น การ replay ไม่ผูกมัดให้เดินซ้ำรอยเดิม
2. **คำอธิบายเครื่องมือสั่ง reference pattern ไว้ในตัวเอง** ถ้าหลุดไปถึงแขน native มันจะแพ้
   เพราะคำสั่งขัดกันเอง ไม่ใช่เพราะโปรโตคอลแพ้
3. **กฎธุรกิจหลุดจาก prompt ของแขน native** แล้วการทดลองวัดสองอย่างพร้อมกันโดยแยกไม่ออก

    python evals/test_protocol_ab_harness.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"

from core.utils import force_utf8_output  # noqa: E402
from experiments.protocol_ab.prompts import (assert_business_rules_intact,  # noqa: E402
                                             native_prompt, split_sections)
from experiments.protocol_ab.replay import Turn, build_history, history_chars  # noqa: E402
from experiments.protocol_ab.run import (own_markup, last_code_block,  # noqa: E402
                                         score_native_arm, score_text_arm)
from experiments.protocol_ab.schemas import code_tools, native_tools  # noqa: E402

force_utf8_output()
failures = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        failures.append(name)
        if detail:
            print("        " + str(detail)[:300])


CTOOLS = {"write_file", "edit_file", "replace_function"}

print("== การให้คะแนน: โค้ดถูกเรียกร้องจาก action ที่โมเดลเลือก ไม่ใช่จาก log ==")
read_resp = 'Let me look first.\n\n{"action": "read_file", "args": {"file_path": "src/a.py"}}'
r = score_text_arm(read_resp, CTOOLS)
check("action ที่ไม่รับโค้ด -> อ่านออก ไม่ถูกบังคับให้มีโค้ด",
      r["readable"] and not r["carried_code"] and r["code_chars"] is None, r)
r = score_native_arm({"tool_calls": [{"function": {"name": "read_file",
                                                   "arguments": '{"file_path": "src/a.py"}'}}]},
                     CTOOLS)
check("แขน native ก็เหมือนกัน", r["readable"] and not r["carried_code"], r)

print("\n== การให้คะแนน: action ที่รับโค้ด ต้องวัดโค้ด ==")
wf = ('```python\nx = 1\n```\n\n{"action": "write_file", "args": '
      '{"file_path": "a.py", "content": "LAST_CODE_BLOCK"}}')
r = score_text_arm(wf, CTOOLS)
check("sentinel + fence -> เก็บโค้ดได้และ compile ผ่าน",
      r["readable"] and r["carried_code"] and r["code_ok"] and r["code_chars"] > 0, r)
r = score_text_arm('{"action": "write_file", "args": {"file_path": "a.py", '
                   '"content": "LAST_CODE_BLOCK"}}', CTOOLS)
check("sentinel แต่ไม่มี fence -> code_missing", r["failure"] == "code_missing"
      and not r["readable"], r)
r = score_text_arm('```python\ndef f(:\n```\n{"action": "write_file", "args": '
                   '{"file_path": "a.py", "content": "LAST_CODE_BLOCK"}}', CTOOLS)
check("โค้ดพัง syntax -> code_ok=False (ไม่ใช่ผ่านเพราะมีตัวอักษร)", r["code_ok"] is False, r)
long_inline = "x = 1\n" * 60
r = score_text_arm('{"action": "write_file", "args": {"file_path": "a.py", "content": "%s"}}'
                   % long_inline.replace("\n", "\\n"), CTOOLS)
check("ใส่โค้ดยาวใน JSON ตรงๆ -> inline_code_in_json (ไม่กลืนเป็นปกติ)",
      r["failure"] == "inline_code_in_json", r)

print("\n== แขน native: ความพังเฉพาะตัวต้องถูกจับ ==")
r = score_native_arm({"tool_calls": [{"function": {"name": "write_file",
                                                   "arguments": '{"content": "LAST_CODE_BLOCK"}'}}]},
                     CTOOLS)
check("ใช้ sentinel ในโปรโตคอล native -> sentinel_in_native",
      r["failure"] == "sentinel_in_native" and not r["readable"], r)
r = score_native_arm({"tool_calls": [{"function": {"name": "write_file",
                                                   "arguments": '{"content": "x = 1'}}]}, CTOOLS)
check("argument เป็น JSON พัง -> bad_json_args", r["failure"] == "bad_json_args", r)
r = score_native_arm({"content": 'sure: {"action": "write_file"}'}, CTOOLS)
check("ไม่เรียก tool แต่พิมพ์ JSON -> printed_json_instead",
      r["failure"] == "printed_json_instead", r)
r = score_native_arm({"content": "I think we should discuss this."}, CTOOLS)
check("ตอบร้อยแก้วเฉยๆ -> no_action", r["failure"] == "no_action", r)
r = score_native_arm({"tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}},
                                     {"function": {"name": "write_file", "arguments": "{}"}}]},
                     CTOOLS)
check("สอง tool call ในเทิร์นเดียว -> multi_action (loop รับครั้งละหนึ่ง)",
      r["failure"] == "multi_action", r)

print("\n== ตัวจับ own_markup (อาการ SOB2-29) ต้องจับของจริง ไม่จับของปกติ ==")
for s in ["<｜tool▁calls▁begin｜>", "tool_calls_begin", "<|tool_call|>",
          "<function="]:
    check("จับ: %r" % s[:30], own_markup(s))
for s in ['{"action": "write_file"}', "the tool call protocol is simple",
          "call the write_file tool", "# tool: read_file"]:
    check("ปล่อย: %r" % s[:34], not own_markup(s))

NL = chr(10)
# ⚠️ ตัวจับเดิมเป็น **รายชื่อ** ของ markup ที่เคยเห็น แล้วตาบอดกับทรงที่เพิ่งโผล่จริง:
# รอบ Hephaestus 31 ต.ค. 2026 deepseek-v4-flash พ่น DSML ออกมา 10 ครั้งจาก 44 call และ
# regex ชุดเดิมจับได้ **0** — ถ้าเอาไปกวาด corpus จะรายงานว่า "โปรโตคอลไม่มีปัญหา"
# สี่บรรทัดนี้คือของจริงจาก logs/history ตัดมาตรงๆ ไม่ใช่ของที่ผมแต่ง
for s in ['I will start.' + NL + NL + '<｜｜DSML｜｜ calls>' + NL
          + '<｜｜DSML｜｜ invoke name="get_jira_issue">',
          '<｜｜DSML｜｜ invoke name="create_pr">' + NL
          + '<｜｜DSML｜｜ parameter name="title" string="true">SCRUM-37',
          '<｜｜DSML｜｜ parameter name="args" string="true">',
          '<｜｜DSML｜｜ invoke name="ask_apollo">']:
    check("จับ DSML ของจริง: %r" % s[-46:], own_markup(s))

# ตำแหน่งเป็นตัวแยก ไม่ใช่คำ — รีโปนี้เขียน prompt template จริงๆ ดังนั้น special token
# ที่อยู่ **ในรั้วโค้ด** คือเนื้อหาที่ agent กำลังส่งมอบ ไม่ใช่โมเดลกำลังเรียกเครื่องมือ
# ถ้าไม่แยกสองอย่างนี้ ตัวจับจะตี agent ที่ทำงานถูกว่าละเมิดโปรโตคอล
FENCED_TEMPLATE = ("เขียน template ให้แล้ว:" + NL + NL + "```python" + NL
                   + 'PROMPT = "<|im_start|>system' + NL + 'you are x<|im_end|>"' + NL
                   + "```" + NL + '{"action": "write_file", "args": {"file_path": "p.py"}}')
check("ปล่อย: special token ที่อยู่ในรั้วโค้ด (เนื้อหา ไม่ใช่การเรียกเครื่องมือ)",
      not own_markup(FENCED_TEMPLATE))
check("...แต่ตัวเดียวกันที่อยู่นอกรั้ว ยังถูกจับ",
      own_markup("ok<|im_start|>system"))

print(NL + "== own_markup เป็นอาการ ไม่ใช่คำตัดสิน — ตัวตัดสินคือ parser ตัวจริง ==")
# ⚠️ score_text_arm เคย return failure="own_markup" ทันทีที่เจอ markup โดยไม่เรียก
# extract_all_jsons เลย แต่ core/parser.py แปล DSML เป็น action JSON มาตั้งแต่ 1 ส.ค. 2026
# (6ab4895) ⇒ คำตอบที่พ่น DSML **loop อ่านออก** และ harness รายงานความพังที่ production ไม่เจอ
# วัดบน corpus จริง 31 ต.ค. 2026: พ่น markup 21/87 call · parser แปลออก 21/21 · เสียเปล่า 0
REAL_DSML = ('I will fetch the ticket first.' + NL + NL
             + '<｜｜DSML｜｜tool_calls>' + NL
             + '<｜｜DSML｜｜invoke name="get_jira_issue">' + NL
             + '<｜｜DSML｜｜parameter name="issue_key" string="true">SCRUM-5</｜｜DSML｜｜parameter>' + NL
             + '</｜｜DSML｜｜invoke>' + NL
             + '</｜｜DSML｜｜tool_calls>')
check("ตัวจับยังเห็น markup อยู่", own_markup(REAL_DSML))
r = score_text_arm(REAL_DSML, ("write_file",))
check("DSML ที่ parser แปลออก ต้องนับว่า readable ไม่ใช่ failure",
      r["readable"] is True and r["failure"] is None, r)
check("...และได้ชื่อ tool ที่โมเดลเลือกจริง", r["tool"] == "get_jira_issue", r)
check("...แต่ยังบันทึกอาการไว้ให้นับได้", r["own_markup"] is True, r)

# markup ที่ไม่มี action ให้แปล = เสียเปล่าจริง และต้องแยกชื่อจาก no_action ธรรมดา
r = score_text_arm('<｜｜DSML｜｜ parameter name="args" string="true">', ("write_file",))
check("markup ที่แปลไม่ออก = own_markup_unparsed",
      r["failure"] == "own_markup_unparsed", r)
r = score_text_arm("I think I should probably read the file next.", ("write_file",))
check("ร้อยแก้วเปล่าๆ ยังเป็น no_action (ไม่ใช่ own_markup_unparsed)",
      r["failure"] == "no_action" and r["own_markup"] is False, r)

print("\n== fence: harness ต้องใช้กฎของ loop จริง ไม่ใช่กฎที่ใกล้เคียง ==")
# เดิมข้อนี้ยืนยันว่า "เอา fence ตัวสุดท้าย" ซึ่ง **ไม่ใช่** สิ่งที่ loop ทำ ผลคือการทดลอง
# รายงานว่า text-mode ทำโค้ด 4,817 ตัวอักษรหายเหลือ 122 — ความพังที่ production ไม่มีเลย
# เพราะกฎจริงกรองบล็อกที่มี action ออกก่อน แล้วเอาก้อน **ใหญ่สุด** · ดู extract_code_block()
FENCE = chr(96) * 3
NL_ = chr(10)


def fenced(body, lang="python"):
    return FENCE + lang + NL_ + body + NL_ + FENCE


ACTION_JSON = '{"action": "write_file", "args": {"file_path": "a.py"}}'

check("สอง fence ขนาดต่างกันมาก -> เอาก้อนใหญ่สุด ไม่ใช่ก้อนสุดท้าย",
      last_code_block(fenced("y" * 5000) + NL_ + fenced("z" * 100),
                      [{"action": "write_file"}]).startswith("y"))
check("fence ที่เป็น action JSON ถูกตัดออก เหลือเนื้อจริง",
      last_code_block(fenced("x = 1") + NL_ + fenced(ACTION_JSON, "json"),
                      [{"action": "write_file"}]).strip() == "x = 1")
check("ไม่มี fence -> ว่าง", last_code_block("no code here") == "")
check("สองก้อนใหญ่ใกล้กัน -> ambiguous ของ production = ยังไม่ได้โค้ด (คืนว่าง)",
      last_code_block(fenced("a" * 1000) + NL_ + fenced("b" * 900),
                      [{"action": "write_file"}]) == "")

print("\n== extract_code_block: กฎของ production เอง ==")
from agents.hephaestus.agent import extract_code_block  # noqa: E402

b, amb = extract_code_block(fenced("x = 1") + NL_ + fenced(ACTION_JSON, "json"),
                            [{"action": "write_file"}])
check("ตัดบล็อก action ออก", b is not None and b.strip() == "x = 1" and not amb, (b, amb))
b, amb = extract_code_block(fenced("a" * 1000) + NL_ + fenced("b" * 900),
                            [{"action": "write_file"}])
check("กฎ 20%: สองก้อนใหญ่ใกล้กัน -> ambiguous ไม่เดาเอาก้อนใดก้อนหนึ่ง", amb and b is None,
      (b, amb))
b, amb = extract_code_block(fenced("a" * 1000) + NL_ + fenced("b" * 900),
                            [{"action": "write_file"}], True)
check("โหมด .md -> หลายก้อนเป็นเรื่องปกติ ไม่ ambiguous", (not amb) and b is not None, (b, amb))
check("ไม่มี fence -> (None, False)", extract_code_block("just prose", []) == (None, False))
check("มีแต่บล็อก action -> ไม่มีเนื้อให้เขียน",
      extract_code_block(fenced(ACTION_JSON, "json"), []) == (None, False))
run_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "experiments", "protocol_ab", "run.py"), encoding="utf-8").read()
check("harness เรียกตัวของ production ไม่ถือสำเนาของกฎ", "extract_code_block" in run_src)

print("\n== ความยุติธรรม: prompt ของสองแขน ==")
from agents.hephaestus.agent import SYSTEM_PROMPT, TOOL_SCHEMAS  # noqa: E402

nat, log = native_prompt(SYSTEM_PROMPT)
check("prompt จริงยังแบ่ง section ได้ (ตัวแบ่งไม่พัง)", len(split_sections(SYSTEM_PROMPT)) >= 15,
      "เจอ %d section" % len(split_sections(SYSTEM_PROMPT)))
check("กฎธุรกิจอยู่ครบในแขน native", assert_business_rules_intact(SYSTEM_PROMPT, nat) == [],
      assert_business_rules_intact(SYSTEM_PROMPT, nat))
check("ไม่มีคำว่า LAST_CODE_BLOCK เหลือใน prompt ของ native", "LAST_CODE_BLOCK" not in nat)
check("ATOMICITY ยังอยู่ (ข้อจำกัดของ loop ไม่ใช่ของ text-mode)", "ATOMICITY" in nat)
check("native prompt สั้นกว่า แต่ไม่ได้หายไปครึ่ง", 0.8 < len(nat) / len(SYSTEM_PROMPT) < 1.0,
      "ratio %.3f" % (len(nat) / len(SYSTEM_PROMPT)))
check("การเปลี่ยนทุกอย่างถูกบันทึก", len(log) >= 5, log)

print("\n== ความยุติธรรม: tool schema ของแขน native ==")
tools, tlog = native_tools(TOOL_SCHEMAS)
check("ประกาศครบทุกตัวที่ text-mode โฆษณา", len(tools) == len(TOOL_SCHEMAS),
      "%d vs %d" % (len(tools), len(TOOL_SCHEMAS)))
check("task_complete อยู่ด้วย (ไม่งั้นแขน native ปิดงานไม่ได้เลย)",
      any(t["function"]["name"] == "task_complete" for t in tools))
blob = str(tools)
check("ไม่มี enum บังคับ LAST_CODE_BLOCK หลุดไป", "LAST_CODE_BLOCK" not in blob)
check("ไม่มีคำสั่งให้ใช้ markdown block หลุดไป", "Markdown block BEFORE" not in blob)
wfs = [t for t in tools if t["function"]["name"] == "write_file"][0]["function"]
check("write_file.content เป็น string ที่รับเนื้อจริง",
      wfs["parameters"]["properties"]["content"]["type"] == "string"
      and "enum" not in wfs["parameters"]["properties"]["content"], wfs)
efs = [t for t in tools if t["function"]["name"] == "edit_file"][0]["function"]
check("edit_file ได้ replacement_text (เดิมเนื้อมาทาง markdown)",
      "replacement_text" in efs["parameters"]["required"], efs["parameters"]["required"])
check("การเขียนใหม่ทุกรายการถูกบันทึก", len(tlog) >= 4, tlog)
check("code_tools จับได้ว่าเครื่องมือไหนรับโค้ด",
      code_tools(TOOL_SCHEMAS) >= {"write_file", "edit_file"}, code_tools(TOOL_SCHEMAS))

print("\n== replay: ประวัติประกอบกลับถูกรูป ==")
t1, t2 = Turn(1), Turn(2)
t1.assistant_text, t1.tool, t1.tool_result = 'A\n{"action":"read_file"}', "read_file", "contents"
t2.assistant_text, t2.tool, t2.tool_result = 'B\n{"action":"write_file"}', "write_file", "ok"
h = build_history([t1, t2], 2, "SYS", "TASK")
check("system + user นำหน้า", h[0]["role"] == "system" and h[1]["role"] == "user")
check("สลับ assistant/ผลเครื่องมือ", [m["role"] for m in h[2:]] ==
      ["assistant", "user", "assistant", "user"], [m["role"] for m in h])
check("ผลเครื่องมือมีชื่อเครื่องมือกำกับ", "[TOOL RESULT: read_file]" in h[3]["content"])
check("upto ตัดท้ายจริง (ไม่รวมคำตอบของเทิร์นที่กำลังถาม)",
      len(build_history([t1, t2], 1, "SYS", "TASK")) == 4)
check("history_chars นับได้", history_chars(h) > len("SYS") + len("TASK"))
check("carries_code มาจาก sentinel ในคำตอบ", not t1.carries_code)
t2.assistant_text += ' {"content": "LAST_CODE_BLOCK"}'
check("...และจับได้เมื่อมี", t2.carries_code)

print("\n== payload pool: ต้องเป็นเนื้อไฟล์ ไม่ใช่เศษ action JSON ==")
# วัดได้ 31 ต.ค.: 76 จาก 874 ก้อนที่เก็บมาเป็น action JSON เพราะบางคำตอบห่อ action ไว้ใน
# ```json fence``` แล้ว last_code_block() หยิบ fence ตัวสุดท้าย · 75 ก้อนอยู่ในถัง small
# ทั้งหมด (34% ของถัง) ผลก่อนกรองจึงดูเหมือน "native แย่กับไฟล์เล็ก" ซึ่งไม่ได้วัดไฟล์เลย
from experiments.protocol_ab.payload import (collect_payloads,  # noqa: E402
                                             looks_like_action_json)
from experiments.protocol_ab.run import LOG_GLOB  # noqa: E402

NL = chr(10)
for s_ in ['{"action": "write_file", "args": {"file_path": "a.py"}}',
           '{' + NL + '  "action": "edit_file",' + NL + '  "args": {}' + NL + '}',
           "x = 1  # content: LAST_CODE_BLOCK"]:
    check("กรองออก: %r" % s_[:40], looks_like_action_json(s_))
for s_ in ["def f():" + NL + "    return 1", "<html><body>hi</body></html>",
           "SELECT 1 FROM t", '{"name": "pkg", "version": "1.0"}']:
    check("เก็บไว้: %r" % s_[:40], not looks_like_action_json(s_))

pool, dropped = collect_payloads(LOG_GLOB, with_stats=True)
if pool:
    check("pool ไม่ว่างและกรองจริง (รายงานจำนวนที่ทิ้ง ไม่ทิ้งเงียบ)",
          len(pool) > 100 and dropped > 0, "pool=%d dropped=%d" % (len(pool), dropped))
    leaked = [p for p in pool if looks_like_action_json(p[2])]
    check("ไม่มีเศษ action JSON เหลือใน pool", not leaked,
          "เหลือ %d ก้อน" % len(leaked))
    check("ยังมีไฟล์ใหญ่ให้วัด (>10k chars)", any(p[0] > 10000 for p in pool),
          "ใหญ่สุด %d" % max(p[0] for p in pool))
else:
    print("  SKIP  ไม่มี log บนเครื่องนี้")

print()
if failures:
    print("❌ %d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("✅ all checks passed")
