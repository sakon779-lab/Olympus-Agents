# -*- coding: utf-8 -*-
"""Gate 0 — is a card ready to be designed, before any token is spent? (core/card_ready.py, OLY-47)

After Augment's ticket quality gate. No LLM, no network: Jira, Prometheus and the KB are stubbed.
Calibrated 15 Nov 2026 on every real card: ONODE 31/31 ready (the cards the chain built), MVPIT
88/89; a card that only says "make X" is not.

Run: python evals/test_card_ready.py
"""
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from core.card_ready import check, report  # noqa: E402

FAILURES = []


def ok(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


# real shapes, trimmed: ONODE-2 has no markdown headings, its sections are plain lines
ONODE2 = """สิ่งที่ต้องทำ
API ตีราคาบัตรจอดรายเดือน: POST /passes/quote รับประเภทรถและจำนวนเดือน แล้วตอบส่วนลด และราคารวมเป็นบาท ยังไม่มีฐานข้อมูล — เป็นการคำนวณล้วน (ไม่แตะ /fees/quote ของ ONODE-1)
กติการาคา
ราคาต่อเดือน: car = 1500 บาท, motorcycle = 600 บาท
Worked examples (เป็น oracle ของเทส)
car, 1 → discount 0, price 1500
car, 6 → discount 10, price 8100"""
# ONODE-50: the acceptance is a numbered Wanted list
ONODE50 = """## ปัญหา / Problem
ปุ่ม "ซื้อเลย" บน /web/quote พาไป /web/buy แต่หน้านี้ยังไม่มี — ผู้ใช้ที่ดูราคาแล้วกดซื้อเจอ 404 การซื้อจบไม่ได้บนเว็บ
## สิ่งที่ต้องการ / Wanted
หน้า GET /web/buy (public ไม่ต้อง login) รับ query vehicle และ months จากหน้า quote:
1. แสดงสิ่งที่เลือก: ประเภทรถ, จำนวนเดือน และราคา
2. ช่องกรอก "ทะเบียนรถ" และปุ่ม "ยืนยันซื้อ" → เรียก POST /passes
3. ซื้อสำเร็จ (201): แสดงบัตรที่ได้ — ห้ามแสดง txn_id
## นอกขอบเขต / Out of scope
- การเปลี่ยนแปลง API ใดๆ"""
MVPIT = """## User Story
ในฐานะผู้ดูแลระบบ ฉันต้องการผูก custom domain เข้ากับแอปพลิเคชัน เพื่อให้ผู้ใช้เข้าถึงผ่านโดเมนทางการของเรา
## Acceptance Criteria
- Given ผู้ดูแลระบบตั้งค่า DNS แล้ว When บันทึกการตั้งค่า Then ระบบให้บริการผ่าน HTTPS ได้
## Out of Scope
- การจัดการ DNS records ฝั่งผู้ใช้"""

print("== 1. cards the chain built are ready ==")
for name, text, kind in (("ONODE-2 (plain-line sections + arrow examples)", ONODE2, "Story"),
                         ("ONODE-50 (a numbered Wanted list is the acceptance)", ONODE50, "Story"),
                         ("MVPIT (User Story + Given/When/Then)", MVPIT, "Story")):
    r = check("x", text, kind)
    ok(name, r["ready"], r)

print("\n== 2. what makes a card not ready ==")
r = check("ทำหน้า login", "ทำหน้า login ให้หน่อย ใช้ Google ได้", "Story")
ok("a one-liner is missing what, done and scope", r["missing"] == ["what", "done", "scope"], r)
r = check("x", ONODE2.replace("(ไม่แตะ /fees/quote ของ ONODE-1)", ""), "Story")
ok("no word on what it does not touch → scope missing", r["missing"] == ["scope"], r)
no_done = MVPIT.replace("## Acceptance Criteria\n- Given ผู้ดูแลระบบตั้งค่า DNS แล้ว When บันทึกการตั้งค่า Then ระบบให้บริการผ่าน HTTPS ได้\n", "")
r = check("x", no_done + "\nเพิ่มรายละเอียดอีกเล็กน้อยเพื่อให้ยาวพอสำหรับเกณฑ์ความยาวขั้นต่ำของการ์ดนี้ " * 2, "Story")
ok("no acceptance, no examples → done missing", r["missing"] == ["done"], r)
r = check("[BUG] ผูก domain ไม่ได้", MVPIT, "Story")
ok("a [BUG] card must say what happens now", "now" in r["requires"] and r["missing"] == ["now"], r)
r = check("x", MVPIT + "\n## อาการ\nตอนนี้เปิดโดเมนแล้วเบราว์เซอร์เตือนใบรับรองไม่ปลอดภัย", "Bug")
ok("…and is ready once it does", r["ready"], r)
r = check("x", MVPIT + "\nส่วนลดของสมาชิก TBD", "Story")
ok("an open question left in the card blocks it, quoted", not r["ready"] and r["open_questions"]
   and "TBD" in r["open_questions"][0], r)
rep = report("ZZC-1", check("ทำหน้า login", "ทำหน้า login ให้หน่อย", "Story"))
ok("the comment names each missing part and how to write it",
   "เสร็จเมื่อ / Done when" in rep and "นอกขอบเขต / Out of scope" in rep and "Given" in rep, rep)
ok("…and a ready card gets no comment", report("ZZC-2", check("x", MVPIT, "Story")) == "")

print("\n== 3. a team changes the rule without editing Olympus ==")
r = check("x", ONODE2.replace("(ไม่แตะ /fees/quote ของ ONODE-1)", ""), "Story", {"requires": ["what", "done"]})
ok("requires: a team that does not write out-of-scope", r["ready"], r)
vague = "เรื่องที่ต้องทำมีรายละเอียดยาวพอสมควร " * 8 + "\nไม่แตะส่วนอื่น\nหลักฐานยืนยัน\n- ผ่านการตรวจของทีม"
ok("…a team's own word for done", check("x", vague, "Story")["missing"] == ["done"]
   and check("x", vague, "Story", {"words": {"done": ["หลักฐานยืนยัน"]}})["ready"])

print("\n== 4. Themis's gate: policy, Jira failing open, the comment ==")
import agents.themis.agent as th  # noqa: E402
import core.tools.jira_ops as jo  # noqa: E402
import core.roles as roles  # noqa: E402
posted, calls = [], []
_api, _cmt, _decl = jo._jira_api, jo.add_issue_comment, roles.declared_project


def fake_api(method, url, payload=None):
    calls.append(url)
    if "ZZC-500" in url:
        return 500, "boom"
    desc = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
        {"type": "text", "text": "ทำหน้า login ให้หน่อย" if "ZZC-1" in url else MVPIT}]}]}
    return 200, {"fields": {"summary": "s", "description": desc, "issuetype": {"name": "Story"}}}


jo._jira_api = fake_api
jo.add_issue_comment = lambda k, t: posted.append((k, t)) or True
roles.declared_project = lambda k: {}
try:
    g = th.card_readiness("ZZC-1")
    ok("enforce: a vague card is not ready and gets the comment", g["ready"] is False and posted
       and posted[-1][0] == "ZZC-1" and "ยังไม่เริ่ม chain" in posted[-1][1], (g, posted))
    posted.clear()
    ok("a ready card passes with no comment", th.card_readiness("ZZC-2")["ready"] and not posted)
    ok("Jira not answering never blocks", th.card_readiness("ZZC-500")["ready"])
    os.environ["OLYMPUS_POLICY_REVIEW_CARD_READY"] = "advisory"
    g = th.card_readiness("ZZC-1")
    ok("advisory: the comment says the chain goes on, and it does",
       g["ready"] is True and "advisory" in posted[-1][1], (g, posted[-1:]))
    os.environ["OLYMPUS_POLICY_REVIEW_CARD_READY"] = "off"
    n = len(calls)
    ok("off: no Jira call at all", th.card_readiness("ZZC-1")["ready"] and len(calls) == n)
finally:
    os.environ.pop("OLYMPUS_POLICY_REVIEW_CARD_READY", None)
    jo._jira_api, jo.add_issue_comment, roles.declared_project = _api, _cmt, _decl

print("\n== 5. the chain: gate 0 runs on a first design round only ==")
import a2a.choreography as ch  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
fake_prom = types.ModuleType("agents.prometheus.agent")
ran = []
fake_prom.run_prometheus_task = lambda task, **kw: ran.append(task) or "✅ designed"
_saved_prom = sys.modules.get("agents.prometheus.agent")
sys.modules["agents.prometheus.agent"] = fake_prom
_cr, _gdc, _adv = th.card_readiness, ac.get_design_contract, None
asked = []
th.card_readiness = lambda k, post=True: asked.append(k) or {"ready": False, "missing": ["done"],
                                                              "open_questions": [], "mode": "enforce"}
ac.get_design_contract = lambda k: None
try:
    import tools.blast_radius as br  # noqa: E402
    _adv = br.early_advisory
    br.early_advisory = lambda k: ""
    out = ch.on_design_requested({"payload": {"issue_key": "ZZC-1"}})
    ok("a card gate 0 refuses: Prometheus never runs, nothing is emitted", out == [] and not ran and asked == ["ZZC-1"],
       (out, ran, asked))
    asked.clear()
    out = ch.on_design_requested({"payload": {"issue_key": "ZZC-1", "gaps": ["E2 missing"], "revision": 1}})
    ok("a revision is not judged again", not asked and ran and out and out[0]["type"] == "design.ready", (asked, out))
    ran.clear()
    ch.on_design_requested({"payload": {"issue_key": "ZZC-1", "finding_id": "SEC-ZZC-1-1"}})
    ok("an Aegis fix card is not judged (its text is the red team's replay)", not asked and ran)
    ran.clear()
    ac.get_design_contract = lambda k: {"ticket": k}
    ch.on_design_requested({"payload": {"issue_key": "ZZC-1"}})
    ok("a card whose contract is already published is not judged", not asked and ran)
finally:
    th.card_readiness, ac.get_design_contract = _cr, _gdc
    if _adv:
        br.early_advisory = _adv
    if _saved_prom is not None:
        sys.modules["agents.prometheus.agent"] = _saved_prom
    else:
        sys.modules.pop("agents.prometheus.agent", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
