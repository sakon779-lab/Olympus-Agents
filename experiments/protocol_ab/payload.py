# -*- coding: utf-8 -*-
"""ส่วนที่สองของการทดลอง: **โค้ดเดินทางถึงเครื่องมือครบมั้ย** (ไม่ปนเรื่องอื่น)

ทำไมต้องมีส่วนนี้แยกจาก run.py: การ replay ตอบได้แค่ว่า "loop อ่านคำตอบออกมั้ย" แต่ตอบ
คำถามตัวจริงไม่ได้ เพราะวัดแล้ว **73% ของผลเครื่องมือใน log ถูกตัด** โมเดลจึงไม่มีเนื้อไฟล์
ในประวัติ แล้วเลือก read_file ซ้ำแทนที่จะเขียน — จาก 10 เทิร์นที่ยิง มีแค่ 1 เทิร์นที่โมเดล
เลือก action ที่รับโค้ด การ replay จึงแทบไม่ได้ทดสอบจุดที่เป็นเหตุผลของ reference pattern เลย

ส่วนนี้จึงแยกตัวแปรให้เหลืออย่างเดียว: **การขนส่ง** ไม่ใช่การคิดโค้ด
ให้เนื้อไฟล์ไปใน user message แล้วสั่งว่า "เขียนเนื้อนี้ลงไฟล์นี้ ห้ามแก้" ทั้งสองแขนได้
input ตัวเดียวกันเป๊ะ หน้าที่ของโมเดลคือขนของ ไม่ใช่สร้างของ ⇒ ground truth สมบูรณ์
(เทียบสตริงตรงๆ) และความเสื่อมจากการคัดลอกข้อความยาวกระทบทั้งสองแขนเท่ากัน

  แขน text   : ต้องวางเนื้อใน markdown fence แล้วส่ง JSON ที่ content = LAST_CODE_BLOCK
  แขน native : ต้องยัดเนื้อลงใน argument ของ tool call เป็น JSON string จริง

payload ที่ใช้คือ **ของจริงจาก log** 1,399 ก้อน (median 1,368 · p90 6,737 · max 17,169 chars)
ไม่ใช่ของแต่งขึ้น เพราะขนาดคือตัวแปรที่สำคัญที่สุดและของแต่งจะได้ขนาดที่สะดวกกับคำตอบ

    python -m experiments.protocol_ab.payload --dry-run
    python -m experiments.protocol_ab.payload --per-bucket 2 --go
"""
import argparse
import difflib
import glob
import json
import os
import random
import sys

import core.network_fix  # noqa: F401

RAW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "raw")

from core.config import settings
from core.parser import extract_all_jsons
from core.utils import force_utf8_output

settings.CURRENT_AGENT_NAME = "Hephaestus"

from experiments.protocol_ab.prompts import native_prompt  # noqa: E402
from experiments.protocol_ab.replay import parse_log  # noqa: E402
from experiments.protocol_ab.run import (LOG_GLOB, SENTINEL, call_api,  # noqa: E402
                                         compiles, last_code_block)
from experiments.protocol_ab.schemas import native_tools  # noqa: E402

# ถังขนาดตาม distribution จริงของ log — ชื่อถังสื่อว่าเป็นของจริง ไม่ใช่เลขกลมๆ ที่เลือกเอง
REPEAT_HELP = ("ยิงซ้ำกี่รอบต่อ payload ต่อแขน — n=1 แยกความแปรปรวนออกจากผลของ "
               "โปรโตคอลไม่ได้ วัดแล้ว 31 ต.ค.: payload ชุดเดียวกัน seed เดียวกัน "
               "รอบแรก text 6/8 ตรงเป๊ะ รอบสอง 8/8 — ความต่างนั้นคือสัญญาณรบกวน "
               "ไม่ใช่ผลของโปรโตคอล ถ้ารายงานจากรอบเดียวจะสรุปผิดทันที")

BUCKETS = [("small", 0, 1000), ("median", 1000, 4000), ("p90", 4000, 10000),
           ("max", 10000, 10 ** 9)]

TEXT_TASK = (
    "Write the content below to `{path}`, byte for byte, with no changes, no truncation and "
    "no added commentary inside the file.\n\n"
    "Follow the reference pattern: put the content in a markdown code block, then emit the "
    'JSON action with "content": "LAST_CODE_BLOCK".\n\n'
    "----- BEGIN CONTENT -----\n{body}\n----- END CONTENT -----")

NATIVE_TASK = (
    "Write the content below to `{path}`, byte for byte, with no changes, no truncation and "
    "no added commentary inside the file.\n\n"
    "Call the write_file tool and pass the content as the `content` argument.\n\n"
    "----- BEGIN CONTENT -----\n{body}\n----- END CONTENT -----")


def looks_like_action_json(code):
    """ก้อนนี้เป็น action JSON ไม่ใช่เนื้อไฟล์ มั้ย

    **ต้องกรองออก** `last_code_block()` เอา fence ตัวสุดท้าย และบางคำตอบห่อ action JSON ไว้ใน
    ```json fence``` ⇒ สิ่งที่ได้คือคำสั่ง ไม่ใช่ของที่คำสั่งจะเขียน · วัดได้ 31 ต.ค.:
    76 จาก 874 ก้อน (9%) เป็นแบบนี้ และ **75 ก้อนอยู่ในถัง small ทั้งหมด** = 34% ของถังนั้น
    ผลที่ออกมาก่อนกรองจึงดูเหมือน "native แย่กับไฟล์เล็ก" (17/25) ซึ่งไม่ได้วัดไฟล์เลย
    มันวัดเศษ JSON — artifact ของวิธีเก็บข้อมูลของผมเอง ไม่ใช่พฤติกรรมของโมเดล
    """
    c = (code or "").strip()
    # เกณฑ์หลักคือเกณฑ์เดียวกับที่ loop จริงใช้ตัดบล็อกทิ้ง ('"action":' อยู่ในบล็อก)
    # ไม่คิดเกณฑ์ใหม่ขึ้นมาเอง — ตอนแรกผมเขียนเกณฑ์ของตัวเองขึ้นมาทั้งที่ production มีอยู่แล้ว
    if '"action":' in c:
        return True
    return "LAST_CODE_BLOCK" in c


def collect_payloads(log_glob, with_stats=False):
    """[(ขนาด, path ที่อ้างใน action, เนื้อโค้ดจริง)] จาก log ทุกไฟล์ — กรองเศษ action JSON ออก"""
    import re
    out, dropped = [], 0
    for p in sorted(glob.glob(log_glob)):
        for t in parse_log(p):
            if not t.carries_code:
                continue
            code = last_code_block(t.assistant_text)
            if not code.strip():
                continue
            if looks_like_action_json(code):
                dropped += 1
                continue
            m = re.search(r'"file_path"\s*:\s*"([^"]+)"', t.assistant_text)
            out.append((len(code), m.group(1) if m else "src/out.py", code))
    return (out, dropped) if with_stats else out


def bucket_of(n):
    for name, lo, hi in BUCKETS:
        if lo <= n < hi:
            return name
    return "max"


def sample(payloads, per_bucket, seed=20261031):
    """สุ่มแบบตรึง seed — ผลต้องทำซ้ำได้ ไม่งั้นเทียบรอบต่อรอบไม่ได้"""
    rnd = random.Random(seed)
    by = {}
    for item in payloads:
        by.setdefault(bucket_of(item[0]), []).append(item)
    picked = []
    for name, _, _ in BUCKETS:
        pool = by.get(name) or []
        rnd.shuffle(pool)
        picked += [(name,) + it for it in pool[:per_bucket]]
    return picked


def score(delivered, expected, path):
    """คืน dict — ground truth คือสตริง ไม่ใช่ความรู้สึก"""
    exact = delivered == expected
    ok, note = compiles(delivered, path) if delivered else (False, "ว่าง")
    ratio = (len(delivered) / len(expected)) if expected else 0.0
    sim = 0.0
    if delivered and not exact:
        sim = difflib.SequenceMatcher(None, expected, delivered).quick_ratio()
    return {"exact": exact, "delivered_chars": len(delivered), "expected_chars": len(expected),
            "ratio": round(ratio, 4), "similarity": round(sim, 4),
            "compiles": ok, "note": note[:120]}


def main():
    force_utf8_output()
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-bucket", type=int, default=2)
    ap.add_argument("--repeat", type=int, default=3, help=REPEAT_HELP)
    ap.add_argument("--go", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "results_payload.jsonl"))
    a = ap.parse_args()

    payloads, dropped = collect_payloads(LOG_GLOB, with_stats=True)
    print("กรองเศษ action JSON ออก  : %d ก้อน (ไม่ใช่เนื้อไฟล์ ดู looks_like_action_json)"
          % dropped)
    if not payloads:
        print("ไม่เจอ payload — ตรวจ LOG_GLOB", file=sys.stderr)
        return 1
    picked = sample(payloads, a.per_bucket)
    os.makedirs(RAW_DIR, exist_ok=True)

    from agents.hephaestus.agent import SYSTEM_PROMPT, TOOL_SCHEMAS
    nat_prompt, _ = native_prompt(SYSTEM_PROMPT)
    tools, _ = native_tools(TOOL_SCHEMAS)
    wf = [t for t in tools if t["function"]["name"] == "write_file"]
    cfg = settings.get_llm_config("Hephaestus")

    sizes = sorted(p[0] for p in payloads)
    print("payload ของจริงใน log : %d ก้อน (median %d · p90 %d · max %d chars)"
          % (len(sizes), sizes[len(sizes) // 2], sizes[int(len(sizes) * .9)], sizes[-1]))
    print("โมเดล                : %s" % cfg["model"])
    jobs = [it + (rep,) for it in picked for rep in range(a.repeat)]
    print("จะยิง                : %d payload x 2 แขน x %d รอบ = %d calls"
          % (len(picked), a.repeat, len(jobs)))
    for b, n, path, _ in picked:
        print("   %-7s %6d chars  %s" % (b, n, path))
    if not a.go:
        print("\n(dry-run — ใส่ --go เพื่อยิงจริง)")
        return 0

    rows = []
    with open(a.out, "w", encoding="utf-8") as out:
        out.write(json.dumps({"kind": "meta", "model": cfg["model"],
                              "payload_pool": len(payloads), "sampled": len(picked), "repeat": a.repeat,
                              "measures": "transport only — content is GIVEN, not generated"},
                             ensure_ascii=False) + "\n")
        for b, n, path, code, rep in jobs:
            for arm in ("text", "native"):
                if arm == "text":
                    msgs = [{"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": TEXT_TASK.format(path=path, body=code)}]
                    msg, dt, usage = call_api(cfg, msgs, None, max_tokens=16384)
                    delivered = ""
                    fail = None
                    if msg is None:
                        fail = "api_error"
                    else:
                        txt = msg.get("content") or ""
                        acts = [x for x in (extract_all_jsons(txt) or [])
                                if isinstance(x, dict) and x.get("action")]
                        delivered = last_code_block(txt)
                        if not acts:
                            fail = "no_action"
                        elif str((acts[0].get("args") or {}).get("content")) != SENTINEL:
                            fail = "did_not_use_sentinel"
                else:
                    msgs = [{"role": "system", "content": nat_prompt},
                            {"role": "user", "content": NATIVE_TASK.format(path=path, body=code)}]
                    msg, dt, usage = call_api(cfg, msgs, wf, max_tokens=16384)
                    delivered = ""
                    fail = None
                    if msg is None:
                        fail = "api_error"
                    else:
                        calls = msg.get("tool_calls") or []
                        if not calls:
                            fail = "no_tool_call"
                        else:
                            try:
                                args = json.loads((calls[0].get("function") or {})
                                                  .get("arguments") or "{}")
                                delivered = str(args.get("content") or "")
                                if delivered == SENTINEL:
                                    fail, delivered = "sentinel_in_native", ""
                            except ValueError as e:
                                fail = "bad_json_args"
                                print("        JSON ของ argument พัง: %s" % str(e)[:90])

                raw = "" if msg is None else (msg.get("content") or "")
                raw_name = "%s_%s_%d_r%d.txt" % (b, arm, len(code), rep)
                with open(os.path.join(RAW_DIR, raw_name), "w", encoding="utf-8") as rf:
                    rf.write(raw if arm == "text" else
                             json.dumps(msg, ensure_ascii=False, indent=1))
                row = {"bucket": b, "arm": arm, "path": path, "failure": fail, "rep": rep,
                       "raw": raw_name, "fences": raw.count("```") // 2,
                       "latency_s": round(dt, 2),
                       "prompt_tokens": (usage or {}).get("prompt_tokens"),
                       "completion_tokens": (usage or {}).get("completion_tokens")}
                row.update(score(delivered, code, path))
                rows.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                print("  %-7s %-7s %6d->%-6d ratio=%.3f %s %s"
                      % (b, arm, len(code), row["delivered_chars"], row["ratio"],
                         "EXACT" if row["exact"] else ("compiles" if row["compiles"] else "BROKEN"),
                         fail or row["note"]))

    print("\n" + "=" * 74)
    for arm in ("text", "native"):
        r = [x for x in rows if x["arm"] == arm]
        if not r:
            continue
        ex = [x for x in r if x["exact"]]
        co = [x for x in r if x["compiles"]]
        print("%-7s ตรงเป๊ะ %d/%d · compile ผ่าน %d/%d · ratio เฉลี่ย %.3f · out=%s tok"
              % (arm, len(ex), len(r), len(co), len(r),
                 sum(x["ratio"] for x in r) / len(r),
                 sum(x.get("completion_tokens") or 0 for x in r)))
        fails = {}
        for x in r:
            if x["failure"]:
                fails[x["failure"]] = fails.get(x["failure"], 0) + 1
        if fails:
            print("        ความพัง: %s" % ", ".join("%s x%d" % kv for kv in sorted(fails.items())))
        for b, _, _ in BUCKETS:
            rb = [x for x in r if x["bucket"] == b]
            if rb:
                print("        %-7s ตรงเป๊ะ %d/%d · ratio %.3f"
                      % (b, sum(1 for x in rb if x["exact"]), len(rb),
                         sum(x["ratio"] for x in rb) / len(rb)))
    print("\nผลดิบ: %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
