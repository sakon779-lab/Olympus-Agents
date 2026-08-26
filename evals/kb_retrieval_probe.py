# -*- coding: utf-8 -*-
"""SCRUM-65: วัดคุณภาพการค้นความรู้กับกราฟจริง ก่อน/หลังแตะ retrieval

    python evals/kb_retrieval_probe.py before.json      # ก่อนแก้
    python evals/kb_retrieval_probe.py after.json       # หลังแก้ แล้วเทียบสองไฟล์

ตัวนี้ไม่ใช่ eval แบบผ่าน/ไม่ผ่าน — มันต้องมีกราฟจริงถึงจะรัน และคำตอบขยับได้ตามข้อมูลที่ ingest
เข้ามาใหม่ หน้าที่ของมันคือทำให้คำว่า "ไม่ regress" มีตัวเลขรองรับ แทนที่จะเป็นความรู้สึก
เกณฑ์ที่ใช้ตัดสินตอนเพิ่มเลนโค้ด (26 ส.ค. 2026): ตั๋วที่เคยเป็นอันดับหนึ่งต้องยังอยู่ในคำตอบ
ทุกข้อ — ไม่ใช่ "คะแนนรวมดีขึ้น" เพราะคะแนนรวมดีขึ้นได้ทั้งที่บางคำถามพังลง
"""
import json
import os
import sys

sys.path.insert(0, r"D:\Project\Olympus-Agents")
sys.stdout.reconfigure(encoding="utf-8")
os.environ["A2A_CHOREOGRAPHY"] = "off"
from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"
from core.agent_context import set_issue_key
from core.tools.apollo_client import _ASK_CACHE, ask_apollo

# คำถาม + สิ่งที่ต้องปรากฏในคำตอบถึงจะเรียกว่าถูก (must)
QUESTIONS = [
    # MVPitch — 5 ข้อที่ตกเพราะคำตอบอยู่ในโหนดโค้ด
    ("MVPIT-1", "PktAnchorPair มีฟิลด์อะไรบ้าง", ["PktAnchorPair"]),
    ("MVPIT-1", "ทำไมค่า CMD ของ protocol ถึงเริ่มที่ 0x10", ["anchor_slot", "CMD_"]),
    ("MVPIT-1", "anchor firmware ใช้บอร์ดอะไร และใช้ library ตัวไหนบ้าง",
     ["heltec_wifi_lora_32_V3", "RadioLib"]),
    ("MVPIT-1", "คอลัมน์ hub_bench_enabled อยู่ตารางไหน", ["hub_bench_enabled"]),
    ("MVPIT-1", "ไฟล์ admin/actions.ts ดึงอะไรมาจากไหนบ้าง", ["supabase/server", "next/cache"]),
    # MVPitch — 5 ข้อที่ผ่านอยู่แล้ว ต้องยังผ่าน
    ("MVPIT-1", "MVPitch มี subscription plan อะไรบ้าง ใครเป็นคนจ่าย", ["Bronze", "Pro"]),
    ("MVPIT-1", "ใครต้องจ่ายอะไรถึงจะใช้ hardware tracking ได้", ["Pro"]),
    ("MVPIT-1", "ความแม่นยำของ BLE RSSI ในการหาตำแหน่งผู้เล่นเท่าไหร่", ["3-5m"]),
    ("MVPIT-1", "ทำไมกด downgrade กลุ่มจาก pro เป็น free แล้ว error", ["MVPIT-2"]),
    ("MVPIT-1", "mvpitch-docs อธิบาย Hub Python Code ไว้ว่าอย่างไร", []),   # ต้องไม่ยกของ archived
    # DecoLens — ชุดที่ SCRUM-50 ใช้ tune ห้ามพัง
    ("DECO-1", "DecoLens คืออะไร", ["DecoLens"]),
    ("DECO-1", "เพดานค่าใช้จ่ายต่อวันเท่าไหร่", []),
    ("DECO-1", "affiliate link ทำงานยังไง", []),
    ("DECO-1", "reranker ใช้โมเดลอะไร", []),
    # PLRS — โปรเจกต์ที่ตั๋วเยอะที่สุด ตั๋วต้องไม่ถูกโหนดโค้ดเบียดหลุด
    ("PLRS-1", "การจองที่จอดรถมีขั้นตอนอะไรบ้าง", []),
    ("PLRS-1", "soft-lock TTL กี่นาที", []),
    ("PLRS-1", "ค่าปรับเกินเวลาคิดยังไง", []),
    ("PLRS-1", "driver signup ต้องส่งฟิลด์อะไรบ้าง", []),
    # SCRUM — โปรเจกต์ของ Olympus เอง
    ("SCRUM-1", "Themis gate 3 ทำงานยังไง", []),
    ("SCRUM-1", "RUN_TOKEN_CAP มีไว้ทำอะไร", []),
]


def probe(out_path):
    rows = []
    for scope, q, must in QUESTIONS:
        set_issue_key(scope)
        _ASK_CACHE.clear()
        try:
            ans = ask_apollo(q)
        except Exception as e:                                # noqa: BLE001
            ans = f"ERROR {type(e).__name__}: {e}"
        heads = [ln.strip() for ln in ans.splitlines()
                 if ln.startswith(("📄", "🎯", "🧩", "❌", "❓"))]
        import re as _re
        rows.append({"scope": scope, "q": q, "must": must,
                     "heads": heads[:6],
                     # เก็บ "ตั๋วที่ปรากฏในคำตอบทั้งก้อน" ไม่ใช่แค่ที่โผล่ในหัวข้อ — ไม่งั้นเวลา
                     # เลนใหม่เบียดหัวข้อ จะดูเหมือนตั๋วหายทั้งที่มันยังอยู่ในคำตอบ
                     "tickets": sorted(set(_re.findall(r"Ticket: ([A-Z]+-[\w-]+)", ans))),
                     "hit": all(m in ans for m in must) if must else None,
                     "len": len(ans)})
        mark = {True: "PASS", False: "MISS", None: "----"}[rows[-1]["hit"]]
        print(f"  [{mark}] {scope:9} {q[:44]:46} {' | '.join(h[:46] for h in heads[:2])}")
    json.dump(rows, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    scored = [r for r in rows if r["hit"] is not None]
    print(f"\nข้อที่มีเฉลย: ผ่าน {sum(1 for r in scored if r['hit'])}/{len(scored)}"
          f" · บันทึกทั้ง {len(rows)} ข้อไว้ที่ {out_path}")
    return rows


if __name__ == "__main__":
    probe(sys.argv[1] if len(sys.argv) > 1 else "baseline.json")
