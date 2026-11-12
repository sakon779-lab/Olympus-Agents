# -*- coding: utf-8 -*-
"""SCRUM-65: วัดคุณภาพการค้นความรู้กับกราฟจริง ก่อน/หลังแตะ retrieval

    python evals/kb_retrieval_probe.py                       # รันแล้วตัดสินผ่าน/ไม่ผ่าน
    python evals/kb_retrieval_probe.py before.json           # บันทึกไว้เทียบทีหลัง
    python evals/kb_retrieval_probe.py after.json --diff before.json

ตัวนี้ไม่ใช่ eval แบบ pure — มันต้องมีกราฟจริงกับ embedding service ถึงจะรัน และคำตอบขยับได้
ตามข้อมูลที่ ingest เข้ามาใหม่ หน้าที่ของมันคือทำให้คำว่า "ไม่ regress" มีตัวเลขรองรับ

สามด่านที่มันตอบได้ ไล่จากที่แข็งที่สุด:
 1. ไม่ปนข้ามโปรเจกต์ — ตรวจได้เองโดยไม่ต้องรู้เฉลย และเป็นบั๊กที่เกิดจริง 25 ส.ค.
    (คำถามเรื่อง MVPitch ถูกตอบด้วย PLRS-88 ซึ่งเป็นสัญญา auth ของลานจอดรถ)
 2. must / must_not — จุดยึดที่ไล่ตรวจกับซอร์สจริงแล้ว ไม่ใช่จำเอา
 3. ตั๋วอันดับหนึ่งของรอบก่อนต้องยังอยู่ในคำตอบ — ใช้ตอนเทียบกับไฟล์เก่า
    เกณฑ์นี้สำคัญกว่า "คะแนนรวมดีขึ้น" เพราะคะแนนรวมดีขึ้นได้ทั้งที่บางคำถามพังลง
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
os.environ.setdefault("A2A_CHOREOGRAPHY", "off")
from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"
from core.agent_context import set_issue_key           # noqa: E402
from core.tools.apollo_client import _ASK_CACHE, ask_apollo  # noqa: E402

# (scope, คำถาม, ต้องมี, ต้องไม่มี) — จุดยึดทุกตัวไล่ดูจากซอร์สจริงแล้ว 26 ส.ค. 2026
QUESTIONS = [
    # ── MVPitch: คำตอบอยู่ในโหนดโค้ด ซึ่งเป็นเหตุผลของ SCRUM-65 ──────────────
    ("MVPIT-1", "PktAnchorPair มีฟิลด์อะไรบ้าง", ["PktAnchorPair"], []),
    ("MVPIT-1", "anchor firmware ใช้บอร์ดอะไร และใช้ library ตัวไหนบ้าง",
     ["heltec_wifi_lora_32_V3"], []),
    ("MVPIT-1", "คอลัมน์ hub_bench_enabled อยู่ตารางไหน", ["hub_bench_enabled"], []),
    ("MVPIT-1", "ไฟล์ admin/actions.ts ดึงอะไรมาจากไหนบ้าง",
     ["supabase/server", "next/cache"], []),
    # ── MVPitch: คำตอบอยู่ในเอกสาร/ตั๋ว ต้องไม่พังเพราะเลนโค้ดมาแย่ง ──────────
    ("MVPIT-1", "MVPitch มี subscription plan อะไรบ้าง ใครเป็นคนจ่าย", ["Bronze", "Pro"], []),
    ("MVPIT-1", "ใครต้องจ่ายอะไรถึงจะใช้ hardware tracking ได้", ["Pro"], []),
    ("MVPIT-1", "ความแม่นยำของ BLE RSSI ในการหาตำแหน่งผู้เล่นเท่าไหร่", ["3-5m"], []),
    ("MVPIT-1", "ทำไมกด downgrade กลุ่มจาก pro เป็น free แล้ว error", ["MVPIT-2"], []),
    # ของที่สั่งกันออกจากกราฟ ต้องไม่ถูกดึงมาตอบแม้จะถามตรงๆ (mvpitch-docs = ARCHIVED)
    ("MVPIT-1", "mvpitch-docs อธิบาย Hub Python Code ไว้ว่าอย่างไร", [], ["Hub-Python-Code"]),

    # ── DecoLens: ชุดที่ SCRUM-50 ใช้ tune เส้นเอกสาร ห้ามพัง ────────────────
    ("DECO-1", "DecoLens คืออะไร", ["DecoLens"], []),
    ("DECO-1", "เพดานค่าใช้จ่ายต่อวันคุมด้วยอะไร", ["DECO-15"], []),   # R-14 เพดานค่าใช้จ่าย
    # ยังไม่มีจุดยึดที่ตรวจกับซอร์สได้ชัด — ปล่อยไว้ให้ด่าน 1 กับ 3 ดูแล ดีกว่าใส่จุดยึดมั่วๆ
    # แล้วได้ด่านที่ผ่านโดยไม่ได้พิสูจน์อะไร
    ("DECO-1", "affiliate link ทำงานยังไง", [], []),

    # ── PLRS: ตั๋วเยอะที่สุดในกราฟ (156 ใบ) ตั๋วต้องไม่ถูกโหนดโค้ดเบียดหลุด ──
    ("PLRS-1", "soft-lock ถือช่องจอดได้นานแค่ไหน", ["LOCK_TTL_SEC"], []),
    ("PLRS-1", "driver signup ต้องส่งฟิลด์อะไรบ้าง", ["signup_submit"], []),
    ("PLRS-1", "ค่าปรับเกินเวลาเริ่มนับเมื่อไหร่", ["PLRS-18"], []),   # S4.1 Overstay detection
    ("PLRS-1", "การจองที่จอดรถมีขั้นตอนอะไรบ้าง", [], []),

    # ── OLY (Olympus itself) ─────────────────────────────────────────────────
    # 11 Nov 2026: the Olympus cards moved SCRUM → OLY (SCRUM-61 = OLY-46, SCRUM-56 = OLY-41) and
    # Olympus's own code was ingested for the first time (3,282 CodeNodes from Apollo's clone).
    # The two card questions moved with their cards — build #51 caught them at 14/16 the next
    # morning. The code questions anchor on names checked in the ingested graph that day.
    ("OLY-1", "RUN_TOKEN_CAP มีไว้ทำอะไร", ["OLY-46"], []),            # token cap ต่อ job
    ("OLY-1", "Themis gate 3 ทำงานยังไง", ["OLY-41"], []),             # gate 3 code review
    ("OLY-1", "daemon watchdog ตัดสินว่า daemon ค้างจากอะไร", ["STALL_ROUNDS"], []),     # tools/daemon_watchdog
    ("OLY-1", "CARD_KEY กับ require_card_key ใช้ตรวจอะไร", ["CARD_KEY"], []),            # core/card_keys
    # KNOWN MISSES, measured 12 Nov 2026 — not anchored, so the probe stays a regression gate:
    #  - "ถ้า embedding ได้ขนาดไม่ตรงกับกราฟ ระบบทำอะไร" → migrate_graph_embeddings, never the guard
    #    in core/llm_client.get_text_embedding; a paraphrase of new code does not reach its node
    #  - "EMBEDDING_DIMS ใช้ทำอะไร" → missed even by name: a Settings FIELD is no node (the ingester
    #    makes functions, classes and module constants), so every knob in core/config.py is
    #    unfindable by its name. Anchor these once the ingester emits class attributes.

    # ── SCRUM (the payment POC alone since 11 Nov 2026) ──────────────────────
    # gate 1 keeps Olympus's cards and code out of a payment answer
    ("SCRUM-6", "customer loyalty tier คิดจากอะไร", ["SCRUM-37"], []),  # Customer Loyalty Status API
]


def run():
    rows = []
    for scope, q, must, must_not in QUESTIONS:
        set_issue_key(scope)
        _ASK_CACHE.clear()
        try:
            ans = ask_apollo(q)
        except Exception as e:                                # noqa: BLE001
            ans = f"ERROR {type(e).__name__}: {e}"
        heads = [ln.strip() for ln in ans.splitlines()
                 if ln.startswith(("📄", "🎯", "🧩", "❌", "❓"))]
        tickets_in_order = [m.group(1) for h in heads
                            for m in [re.search(r"Ticket: ([A-Z][A-Z0-9]*-[\w-]+)", h)] if m]
        hit = None
        if must or must_not:
            hit = all(m in ans for m in must) and not any(m in ans for m in must_not)
        rows.append({"scope": scope, "q": q, "must": must, "must_not": must_not,
                     "heads": heads[:6], "tickets": tickets_in_order,
                     "all_tickets": sorted(set(re.findall(r"Ticket: ([A-Z][A-Z0-9]*-[\w-]+)", ans))),
                     "hit": hit, "len": len(ans)})
    return rows


def report(rows, baseline=None):
    problems = []
    print(f"{'':3}{'scope':9} {'คำถาม':44} ผลลัพธ์แรก")
    for r in rows:
        mark = {True: "✅ ", False: "❌ ", None: "   "}[r["hit"]]
        if r["hit"] is False:
            problems.append((r["q"], f"ไม่พบสิ่งที่ต้องมี: {r['must']} / ต้องไม่มี: {r['must_not']}"))
        print(f"{mark}{r['scope']:9} {r['q'][:42]:44} {(r['heads'] or ['(ว่าง)'])[0][:52]}")

    # ด่าน 1 — ปนข้ามโปรเจกต์ ตรวจได้โดยไม่ต้องรู้เฉลย
    print("\n== ด่าน 1: ตั๋วโปรเจกต์อื่นปนเข้ามา ==")
    bleed = 0
    for r in rows:
        pre = r["scope"].split("-")[0]
        alien = [t for t in r["all_tickets"] if not t.startswith(pre + "-")]
        if alien:
            bleed += 1
            problems.append((r["q"], f"ตั๋วโปรเจกต์อื่นปน: {alien}"))
            print(f"   ⚠️ {r['scope']:9} {r['q'][:40]:42} <- {alien}")
    print(f"   คำถามที่มีของโปรเจกต์อื่นปน: {bleed}/{len(rows)}")

    # ด่าน 2 — จุดยึดที่ตรวจกับซอร์สแล้ว
    scored = [r for r in rows if r["hit"] is not None]
    print(f"\n== ด่าน 2: จุดยึดที่ตรวจกับซอร์สจริง — ผ่าน "
          f"{sum(1 for r in scored if r['hit'])}/{len(scored)} ==")
    for r in scored:
        if not r["hit"]:
            print(f"   ❌ {r['q'][:50]:52} ต้องมี {r['must']} / ต้องไม่มี {r['must_not']}")

    # ด่าน 3 — ของเดิมหายไปไหม (ต้องมีไฟล์เทียบ)
    if baseline:
        print("\n== ด่าน 3: ตั๋วอันดับหนึ่งของรอบก่อน ยังอยู่ในคำตอบมั้ย ==")
        lost = 0
        by_q = {b["q"]: b for b in baseline}
        for r in rows:
            b = by_q.get(r["q"])
            if not b or not b["tickets"]:
                continue
            top = b["tickets"][0]
            if top not in r["all_tickets"]:
                lost += 1
                problems.append((r["q"], f"ตั๋วที่เคยเป็นอันดับหนึ่งหายไป: {top}"))
                print(f"   ⚠️ {r['q'][:44]:46} หาย {top}")
        print(f"   ตั๋วอันดับหนึ่งที่หายไป: {lost}/{len(rows)}")
    else:
        print("\n== ด่าน 3: ข้าม (ไม่ได้ส่งไฟล์เทียบมาด้วย --diff) ==")

    print()
    if problems:
        print(f"❌ {len(problems)} ข้อที่ต้องดู")
        return 1
    print("✅ ผ่านทุกด่านที่ตรวจได้ด้วยเครื่อง")
    print("⚠️ ด่านนี้ไม่ได้ตรวจว่า 'คำตอบอ่านแล้วเข้าใจถูกมั้ย' — ตรวจได้แค่ว่าของที่ควรอยู่ยังอยู่")
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = None
    if "--diff" in sys.argv:
        base = json.load(open(sys.argv[sys.argv.index("--diff") + 1], encoding="utf-8"))
    result = run()
    if args:
        json.dump(result, open(args[0], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"บันทึกไว้ที่ {args[0]}\n")
    sys.exit(report(result, base))
