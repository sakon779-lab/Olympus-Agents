# -*- coding: utf-8 -*-
"""A/B: text-mode + reference pattern  vs  native tool-calling — บน log ของรอบงานจริง

คำถามที่การทดลองนี้ตอบ: **การย้ายไปใช้ native tool-calling (ซึ่งเป็นสิ่งที่ framework มาตรฐาน
อย่าง LangChain บังคับให้ทำ) จะดีขึ้นหรือแย่ลงกับงานของเรา**

เหตุผลที่ต้องวัด: reference pattern ถูกเลือกไว้ตอนโมเดลยุค 2024-25 ใส่โค้ดยาวใน JSON argument
ไม่ไหว สมมติฐานนั้นไม่เคยถูกวัดซ้ำ — มันเก่าด้วย *เวลา* ไม่ใช่ด้วยหลักฐาน
และ SOB2-29 (deepseek-reasoner พ่น tool-call ของตัวเองแทน action JSON เสียไปหนึ่งรอบเต็ม)
คือหลักฐานว่า text-mode มีราคาของมันเอง

ตรวจแล้ว 31 ต.ค. 2026: **ทั้ง deepseek-v4-flash และ deepseek-reasoner รองรับ native
tool-calling** (HTTP 200 + tool_calls กลับมาถูกต้องทั้งคู่) แขน B จึงทำได้จริง ไม่ใช่สมมติ

    python -m experiments.protocol_ab.run --list
    python -m experiments.protocol_ab.run --turns 6 --dry-run     # ไม่เสียเงิน ดูว่าจะยิงอะไร
    python -m experiments.protocol_ab.run --turns 20 --go         # ยิงจริง

ค่าตั้งต้นคือ dry-run ต้องพูด --go ออกมาตรงๆ จึงจะเสียเงิน (DeepSeek ถูก แต่การทดลองที่เผลอ
ยิง 150 เทิร์น x 2 แขน x 30k token คือเงินที่ไม่มีใครสั่ง)

⚠️ ข้อจำกัดของผลลัพธ์ อ่าน replay.py ก่อนเชื่อตัวเลข: ผลเครื่องมือใน log ถูกตัด ประวัติที่
ประกอบกลับได้จึงสั้นกว่าของจริงในมิติที่เป็นผู้ต้องสงสัยหลัก (ขนาด context) ตัวเลขที่ได้จึง
เป็น **ขอบล่าง** ของความพัง ไม่ใช่ค่าจริง
"""
import argparse
import glob
import json
import os
import re
import sys
import time

import core.network_fix  # noqa: F401  — ต้องมาก่อน HTTP ทุกครั้ง
import requests

from core.config import settings
from core.parser import extract_all_jsons
from core.utils import force_utf8_output

settings.CURRENT_AGENT_NAME = "Hephaestus"

from experiments.protocol_ab.prompts import (assert_business_rules_intact,  # noqa: E402
                                             native_prompt)
from experiments.protocol_ab.replay import build_history, history_chars, parse_log  # noqa: E402
from experiments.protocol_ab.schemas import code_tools, native_tools  # noqa: E402

# log ของรอบจริงอยู่ที่ checkout หลัก ไม่ได้ถูก clone มาใน worktree (logs/ ถูก gitignore)
# ใช้โฟลเดอร์ของ ENV_FILE เป็นตัวบอกว่า checkout หลักอยู่ไหน — ตัวนั้น resolve เรื่องนี้ไว้แล้ว
# (core/config.py::_resolve_env_file ตาม gitdir: กลับไป) จึงไม่เขียนวิธีหา checkout หลักเป็นใบที่สอง
from core.config import ENV_FILE  # noqa: E402

MAIN_CHECKOUT = os.path.dirname(ENV_FILE)
LOG_GLOB = os.path.join(MAIN_CHECKOUT, "logs", "hephaestus", "*.log")

FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", re.DOTALL)

# ลายเซ็นของ "โมเดลใช้ไวยากรณ์เรียกเครื่องมือของตัวเอง" — อาการของ SOB2-29
#
# ⚠️ ตัวนี้เคยเป็นรายชื่อ: `tool_calls_begin|<\|tool|<｜tool|<function[ =]` ซึ่ง **ตาบอดกับ
# markup ที่เพิ่งโผล่จริง** — รอบ Hephaestus 31 ต.ค. 2026 deepseek-v4-flash พ่น
# `<｜｜DSML｜｜ invoke name="create_pr">` ออกมา 2,711 ตัวอักษร และ regex ชุดนั้นไม่แมตช์แม้แต่
# ตัวเดียว ถ้าเอาไปกวาด corpus จะรายงาน "ไม่มีการละเมิดโปรโตคอล" ทั้งที่มันอยู่ในประวัติ
# (ด่านที่ใช้รายชื่อของสิ่งที่มันตรวจ จะตาบอดจุดเดียวกันแล้วบอกว่าปกติ)
#
# กฎใหม่จับ **รูปร่าง** ไม่ใช่ชื่อ: special token ของตระกูล DeepSeek/Qwen ขึ้นต้น `<|`/`<｜`
# เสมอ และ markup เรียกเครื่องมือมี `invoke name=` / `parameter name=` / `tool_call`
# และกวาดเฉพาะ **นอก code fence** เพราะ reference pattern วางโค้ดไว้ในรั้ว — `<|im_start|>`
# ที่อยู่ในรั้วคือเนื้อหาที่ agent กำลังเขียน (รีโปนี้มี prompt template จริงๆ) ส่วนที่อยู่
# นอกรั้วคือโมเดลกำลังพูด ตำแหน่งเป็นตัวแยก ไม่ใช่คำ
_OWN_MARKUP_SHAPES = re.compile(
    r"<[\|｜]"                       # special-token delimiter ทุกแบบ (<|tool…, <｜｜DSML｜｜…)
    r"|tool[_▁]calls?[_▁]begin"
    r"|</?(?:function|invoke|antml:invoke)[ =>]"
    r"|(?:invoke|parameter)\s+name\s*=",
    re.I)


def own_markup(text):
    """โมเดลใช้ไวยากรณ์ tool-call ของตัวเองแทน action JSON — ดูนอก code fence เท่านั้น"""
    return bool(_OWN_MARKUP_SHAPES.search(FENCE_RE.sub("\n", text or "")))
CODE_ARGS = ("content", "replacement_text", "new_code", "code")
SENTINEL = "LAST_CODE_BLOCK"


def last_code_block(text, tool_calls=None, is_markdown=False):
    """เลือก code block ด้วย **กฎเดียวกับ loop จริง** ไม่ใช่กฎที่ใกล้เคียง

    ชื่อฟังก์ชันยังเป็น last_* ตามเดิมเพื่อไม่แตะผู้เรียก แต่พฤติกรรมเปลี่ยนแล้ว: เดิมเอา
    fence **ตัวสุดท้าย** ซึ่งไม่ใช่ที่ production ทำ ผลคือการทดลองรอบแรกรายงานว่า text-mode
    ทำโค้ด 4,817 ตัวอักษรหายเหลือ 122 — ความพังที่ไม่มีอยู่จริง เพราะกฎจริงกรองบล็อกที่มี
    '"action":' ออกก่อน แล้วเอาบล็อกใหญ่สุด · ตัววัดที่ไม่ตรงกับของจริงรายงานความพังปลอม
    (และผมยัง "แก้" ด้วยการเขียนตัวกรองใบที่สองขึ้นมาใหม่ ทั้งที่ production มีอยู่แล้ว)

    ambiguous ของ production คือการ **ส่งกลับให้โมเดลแก้** ไม่ใช่เขียนไฟล์ผิด จึงคืน "" แล้ว
    ให้ผู้เรียกนับเป็น "ยังไม่ได้โค้ด" ซึ่งตรงกับผลที่รอบงานจริงได้
    """
    from agents.hephaestus.agent import extract_code_block
    block, ambiguous = extract_code_block(text or "", tool_calls or [], is_markdown)
    if ambiguous or not block:
        return ""
    return block


def compiles(code, path_hint=""):
    """คืน (ok, เหตุผล) — ตรวจ syntax จริงเฉพาะ .py ของอื่นตรวจแค่ว่าไม่ว่าง"""
    if not code.strip():
        return False, "ว่าง"
    if path_hint and not path_hint.endswith(".py"):
        return True, ""
    try:
        compile(code, path_hint or "<replay>", "exec")
        return True, ""
    except SyntaxError as e:
        return False, "SyntaxError: %s (บรรทัด %s)" % (e.msg, e.lineno)


def _blank():
    return {"readable": False, "tool": None, "failure": None, "carried_code": False,
            "code_chars": None, "code_ok": None, "code_note": "", "own_markup": False}


def score_text_arm(resp_text, code_tool_names):
    """แขน A — loop อ่านคำตอบนี้ออกมั้ย และถ้า action ที่โมเดลเลือก "รับโค้ด" โค้ดมาถึงครบมั้ย

    **ความต้องการโค้ดมาจาก action ที่โมเดลเลือกเอง ไม่ใช่จากของที่ log เคยบันทึกไว้** —
    รอบแรกผมให้คะแนนผิดแบบนั้น แล้วได้ 17% vs 0% ซึ่งดูเด็ดขาดและไม่มีความหมาย
    (โมเดลตอบ read_file ที่ถูกต้อง แต่ถูกนับ FAIL เพราะรอบจริงเขียนไฟล์ในเทิร์นนั้น)
    """
    r = _blank()
    # own_markup เป็น **อาการ** ไม่ใช่คำตัดสิน — ตัวตัดสินคือ parser ตัวจริงของ production
    #
    # ⚠️ เดิมบรรทัดนี้ `return` ทันทีเมื่อเจอ markup โดยไม่เรียก extract_all_jsons เลย ซึ่งผิด:
    # `core/parser.py::_dsml_to_action_json` **แปล DSML เป็น action JSON มาตั้งแต่ 1 ส.ค. 2026**
    # (6ab4895) และ extract_all_jsons เรียกมันในตัว ⇒ คำตอบที่พ่น DSML ส่วนใหญ่ loop อ่านออก
    # วัดบน corpus จริง 31 ต.ค. 2026: พ่น markup 21 จาก 87 call และ parser แปลออก **21/21**
    # เสียเปล่าจริง 0 · การให้คะแนนแบบเดิมจึงรายงาน "ความพัง" ที่ loop ไม่ได้เจอ ซึ่งเป็น
    # ความผิดพลาดชนิดเดียวกับ 16f60ce (ให้คะแนนด้วยกฎที่ไม่ใช่ของ loop จริง) ซ้ำรอบที่สอง
    r["own_markup"] = own_markup(resp_text or "")
    actions = [a for a in (extract_all_jsons(resp_text or "") or [])
               if isinstance(a, dict) and a.get("action")]
    if not actions:
        # markup ที่ parser แปลไม่ออก = เสียเปล่าจริง แยกชื่อไว้ให้เห็นว่าคนละเรื่องกับ no_action
        r["failure"] = "own_markup_unparsed" if r["own_markup"] else "no_action"
        return r
    if len(actions) > 1:
        r["failure"] = "multi_action"
        r["tool"] = actions[0].get("action")
        return r
    act = actions[0]
    r["tool"] = act.get("action")
    r["readable"] = True
    args = act.get("args") or {}
    if r["tool"] not in code_tool_names:
        return r                              # action นี้ไม่รับโค้ด ไม่มีอะไรให้วัดเรื่องโค้ด
    r["carried_code"] = True
    sentinel_used = any(str(args.get(k, "")) == SENTINEL for k in CODE_ARGS)
    inline = next((str(args[k]) for k in CODE_ARGS
                   if args.get(k) and str(args[k]) != SENTINEL), "")
    if sentinel_used:
        code = last_code_block(resp_text, actions)
    elif len(inline) > 200:
        # ใส่โค้ดลงใน JSON ตรงๆ ทั้งที่โปรโตคอลสั่งใช้ sentinel — คือความพังที่ reference
        # pattern มีไว้กัน บันทึกแยก ไม่ใช่นับเป็นปกติ
        code = inline
        r["failure"] = "inline_code_in_json"
    else:
        code = last_code_block(resp_text, actions)  # ไม่ประกาศ sentinel แต่มี fence ก็ยังรับ
    r["code_chars"] = len(code)
    if not code:
        r["failure"] = "code_missing"
        r["readable"] = False
        return r
    r["code_ok"], r["code_note"] = compiles(code, args.get("file_path") or "")
    return r


def score_native_arm(message, code_tool_names):
    """แขน B — มี tool_call ที่ loop เรียกต่อได้มั้ย และถ้า action รับโค้ด โค้ดใน argument ครบมั้ย"""
    r = _blank()
    calls = message.get("tool_calls") or []
    if not calls:
        txt = message.get("content") or ""
        # แยกสองอาการ: ไม่ตอบอะไรเลย vs ตอบเป็น JSON ข้อความแบบเดิม (ติดนิสัยจากประวัติ)
        r["failure"] = "printed_json_instead" if ("action" in txt and "{" in txt) else "no_action"
        return r
    if len(calls) > 1:
        r["failure"] = "multi_action"
        r["tool"] = (calls[0].get("function") or {}).get("name")
        return r
    fn = calls[0].get("function") or {}
    r["tool"] = fn.get("name")
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except ValueError as e:
        r["failure"] = "bad_json_args"        # โค้ดยาวทำ JSON ของ argument พัง = ความพังที่ลุ้นอยู่
        r["code_note"] = str(e)[:140]
        return r
    r["readable"] = True
    if r["tool"] not in code_tool_names:
        return r
    r["carried_code"] = True
    code = next((str(args[k]) for k in CODE_ARGS if args.get(k)), "")
    if code == SENTINEL:
        r["failure"] = "sentinel_in_native"
        r["readable"] = False
        return r
    r["code_chars"] = len(code)
    if not code:
        r["failure"] = "code_missing"
        r["readable"] = False
        return r
    r["code_ok"], r["code_note"] = compiles(code, args.get("file_path") or "")
    return r


def call_api(cfg, messages, tools=None, max_tokens=8192):
    body = {"model": cfg["model"], "messages": messages, "temperature": 0.0,
            "max_tokens": max_tokens, "stream": False}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    t0 = time.time()
    try:
        resp = requests.post(cfg["base_url"].rstrip("/") + "/chat/completions",
                             headers={"Authorization": "Bearer " + (cfg.get("api_key") or ""),
                                      "Content-Type": "application/json"},
                             json=body, timeout=cfg.get("timeout") or 300)
    except Exception as e:
        return None, time.time() - t0, {"error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    dt = time.time() - t0
    if resp.status_code != 200:
        return None, dt, {"http": resp.status_code, "body": resp.text[:300]}
    data = resp.json()
    return data["choices"][0]["message"], dt, data.get("usage") or {}


def to_native_history(messages):
    """ประวัติ text-mode -> รูปที่แขน native เห็น

    **ตั้งใจไม่แปลงผลเครื่องมือเป็น role=tool** เพราะต้องมี tool_call_id ของจริงซึ่ง log ไม่มี
    การปลอม id ทำให้ประวัติเป็นของปลอมตรงจุดที่โมเดลมองหาความต่อเนื่อง · ผลคือแขน native เห็น
    ประวัติที่ "คำตอบเก่าเป็น JSON ข้อความ" ซึ่งเป็นการ **เสียเปรียบที่ต้องรายงานไว้**: มันถูก
    ชวนให้ทำตามรูปแบบเดิมในประวัติ (โผล่เป็น failure=printed_json_instead / sentinel_in_native)
    ตัวเลขของแขน native จึงเป็นขอบล่างของมันเช่นกัน
    """
    return list(messages)


def pick_turns(turns, n):
    """เทิร์นที่ส่งโค้ดมาก่อน (ตัวแปรหลัก) แล้วเติมด้วยเทิร์นอื่นกระจายตามความลึกของประวัติ"""
    code_turns = [i for i, t in enumerate(turns) if t.carries_code]
    others = [i for i in range(len(turns)) if i not in set(code_turns)]
    picked = code_turns[:n]
    if len(picked) < n and others:
        step = max(1, len(others) // max(1, n - len(picked)))
        picked += others[::step][:n - len(picked)]
    return sorted(set(picked)), code_turns


def summarize(rows, arms):
    lines = []
    for arm in arms:
        r = [x for x in rows if x["arm"] == arm]
        if not r:
            continue
        ok = [x for x in r if x.get("readable")]
        codes = [x for x in r if x.get("carried_code")]
        cok = [x for x in codes if x.get("code_ok")]
        fails = {}
        for x in r:
            if x.get("failure"):
                fails[x["failure"]] = fails.get(x["failure"], 0) + 1
        lines.append("%-7s อ่านออก %d/%d (%.0f%%) | โค้ดใช้ได้ %d/%d | in=%s out=%s tok | %.1fs/เทิร์น"
                     % (arm, len(ok), len(r), 100.0 * len(ok) / len(r), len(cok), len(codes),
                        sum(x.get("prompt_tokens") or 0 for x in r),
                        sum(x.get("completion_tokens") or 0 for x in r),
                        sum(x.get("latency_s") or 0 for x in r) / len(r)))
        if fails:
            lines.append("        ความพัง: %s"
                         % ", ".join("%s x%d" % kv for kv in sorted(fails.items())))
        matched = [x for x in r if x.get("matched_expected_tool")]
        lines.append("        เดินทางเดียวกับรอบจริง %d/%d (เดินคนละทางไม่ใช่ความพัง)"
                     % (len(matched), len(r)))
        # เทียบความยาวโค้ดได้เฉพาะเมื่อโมเดลเลือก action เดียวกับรอบจริง ไม่งั้นเทียบคนละของ
        fid = [(x["code_chars"], x["expected_code_chars"]) for x in codes
               if x.get("expected_code_chars") and x.get("matched_expected_tool")
               and x.get("code_chars")]
        if fid:
            ratios = [c / e for c, e in fid]
            lines.append("        ความยาวโค้ดเทียบรอบจริง (n=%d): %.2fx เฉลี่ย (%.2f-%.2f)"
                         % (len(fid), sum(ratios) / len(ratios), min(ratios), max(ratios)))
    return lines


def main():
    force_utf8_output()
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", help="path ของ log; ไม่ใส่ = ไฟล์ที่มีเทิร์นโค้ดมากสุด")
    ap.add_argument("--turns", type=int, default=6)
    ap.add_argument("--go", action="store_true", help="ยิงจริง (เสียเงิน)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--arm", choices=["text", "native", "both"], default="both")
    ap.add_argument("--agent", default="Hephaestus",
                    help="config โมเดลของ agent ตัวไหน — SOB2-29 พังกับ deepseek-reasoner "
                         "จึงต้องยิงด้วยโมเดลนั้นด้วย: --agent Prometheus")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "results.jsonl"))
    a = ap.parse_args()

    logs = sorted(glob.glob(LOG_GLOB))
    if not logs:
        print("ไม่เจอ log ที่ %s" % LOG_GLOB, file=sys.stderr)
        return 1
    if a.list:
        for p in logs:
            ts = parse_log(p)
            print("%-56s turns=%-4d code-turns=%d"
                  % (os.path.basename(p), len(ts), sum(1 for t in ts if t.carries_code)))
        return 0

    path = a.log or max(logs, key=lambda p: sum(1 for t in parse_log(p) if t.carries_code))
    turns = parse_log(path)
    m = re.search(r"(SCRUM|PLRS|SOB2)-\d+", os.path.basename(path))
    task = "Implement %s" % (m.group(0) if m else "the ticket")

    from agents.hephaestus.agent import SYSTEM_PROMPT, TOOL_SCHEMAS
    nat_prompt, prompt_log = native_prompt(SYSTEM_PROMPT)
    missing = assert_business_rules_intact(SYSTEM_PROMPT, nat_prompt)
    if missing:
        print("❌ กฎธุรกิจหายจาก native prompt: %s — หยุด ไม่งั้นการทดลองวัดสองอย่างพร้อมกัน"
              % missing, file=sys.stderr)
        return 2
    tools, tool_log = native_tools(TOOL_SCHEMAS)
    ctools = code_tools(TOOL_SCHEMAS)
    picked, code_turns = pick_turns(turns, a.turns)
    cfg = settings.get_llm_config(a.agent)
    arms = ["text", "native"] if a.arm == "both" else [a.arm]

    print("log            : %s" % os.path.basename(path))
    print("โมเดล           : %s @ %s" % (cfg["model"], cfg["base_url"]))
    print("เทิร์นทั้งหมด     : %d (ส่งโค้ด %d)" % (len(turns), len(code_turns)))
    print("จะยิง           : %d เทิร์น x %d แขน" % (len(picked), len(arms)))
    print("prompt         : text %d chars -> native %d chars" % (len(SYSTEM_PROMPT),
                                                                 len(nat_prompt)))
    print("tools ประกาศ    : %d (เขียนใหม่ %d รายการ)" % (len(tools), len(tool_log)))
    est = sum(history_chars(build_history(turns, i, SYSTEM_PROMPT, task)) for i in picked)
    print("ประมาณ input    : ~%.2fM chars (~%.2fM tok) x %d แขน  ~= $%.2f ที่ $0.28/Mtok"
          % (est / 1e6, est / 4e6, len(arms), len(arms) * est / 4e6 * 0.28))

    if not a.go:
        print("\n(dry-run — ไม่ยิงอะไร ใส่ --go เพื่อยิงจริง)\n\nเทิร์นที่เลือก:")
        for i in picked:
            t = turns[i]
            print("  #%-3d step=%-4s tool=%-20s code=%-6s history=%d chars"
                  % (i, t.step, t.tool, t.code_chars,
                     history_chars(build_history(turns, i, SYSTEM_PROMPT, task))))
        return 0

    rows = []
    with open(a.out, "w", encoding="utf-8") as out:
        out.write(json.dumps({"kind": "meta", "log": os.path.basename(path),
                              "model": cfg["model"], "agent": a.agent,
                              "prompt_text_chars": len(SYSTEM_PROMPT),
                              "prompt_native_chars": len(nat_prompt),
                              "prompt_changes": prompt_log, "tool_rewrites": tool_log,
                              "turns_total": len(turns), "code_turns": len(code_turns),
                              "limits": "tool results in the log are truncated; numbers are a "
                                        "LOWER bound on failure. native arm sees text-JSON "
                                        "history (no real tool_call_ids) which biases it down."},
                             ensure_ascii=False) + "\n")
        for i in picked:
            t = turns[i]
            hist = build_history(turns, i, SYSTEM_PROMPT, task)
            hchars = history_chars(hist)
            for arm in arms:
                if arm == "text":
                    msgs, use_tools = hist, None
                else:
                    msgs = [{"role": "system", "content": nat_prompt}] + to_native_history(hist)[1:]
                    use_tools = tools
                msg, dt, usage = call_api(cfg, msgs, use_tools)
                if msg is None:
                    row = {"readable": False, "failure": "api_error", "tool": None,
                           "code_chars": None, "code_ok": None,
                           "code_note": json.dumps(usage, ensure_ascii=False)[:220]}
                elif arm == "text":
                    row = dict(score_text_arm(msg.get("content") or "", ctools))
                else:
                    row = dict(score_native_arm(msg, ctools))
                row.update({"turn": i, "step": t.step, "arm": arm,
                            "matched_expected_tool": row.get("tool") == t.tool,
                            "expected_tool": t.tool, "expected_code_chars": t.code_chars,
                            "history_chars": hchars,
                            "prompt_tokens": usage.get("prompt_tokens"),
                            "completion_tokens": usage.get("completion_tokens"),
                            "latency_s": round(dt, 2)})
                rows.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                print("  #%-3d %-7s %-5s tool=%-20s code=%-7s %s"
                      % (i, arm, "READ" if row.get("readable") else "FAIL",
                         row.get("tool"), row.get("code_chars"),
                         row.get("failure") or row.get("code_note") or ""))

    print("\n" + "=" * 74)
    for line in summarize(rows, arms):
        print(line)
    print("\nผลดิบ: %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
