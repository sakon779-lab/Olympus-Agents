# -*- coding: utf-8 -*-
"""No-LLM eval: รีโปที่ไม่ประกาศด่านของตัวเอง ต้องได้ verdict = reject ที่ gate 3

นโยบายผู้ใช้ 30 ต.ค. 2026 · ก่อนหน้านี้ `run_repo_gates` คืน {"ok": True, "declared": False}
ให้รีโปที่ไม่มี `.olympus/gates.json` เลย และผู้เรียกอ่านแค่ `ok` ผลคือ **"ผ่าน" ที่หมายถึง
"ไม่มีอะไรถูกตรวจ"** ซึ่งอ่านไม่ต่างจาก "ตรวจแล้วผ่าน" — วัดได้ตอนนั้น 13 workspace ไม่ประกาศอะไรเลย
มีแต่ SOB2 ที่ประกาศ

ด่านนี้ยืนด้วยสองขา เพราะสองขานี้พังกันคนละแบบ:
  1. ขาพฤติกรรม — ยิง handler จริงโดยสตั๊บ reviewer ให้ APPROVE แล้วบังคับ declared=False
     ถ้า verdict ยัง approve = นโยบายไม่ทำงาน (สตั๊บ reviewer ไว้เพื่อให้ **ด่าน** เป็นตัวเดียว
     ที่ตัดสินผล ไม่ใช่ความเห็นของ LLM)
  2. ขาข้อความ — reject ที่ไม่บอกวิธีแก้ จะถูกมองว่าเป็นด่านเสียแล้วถูกปิด ไม่ใช่ด่านที่ได้กัน
     ของจริง (บทเรียนเดียวกับ sql_guard ที่ปฏิเสธ created_at)

    python evals/test_undeclared_gates_reject.py
"""
import os
import sys
import types

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["A2A_CHOREOGRAPHY"] = "off"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"

import a2a.choreography as ch  # noqa: E402
import core.tools.repo_gates as rg  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:300])


POSTED = []


def _fake_review(key, diff):
    """reviewer ที่พอใจกับทุกอย่าง — ผลที่ออกมาจึงเป็นของด่าน ไม่ใช่ของ LLM"""
    return {"verdict": "APPROVE", "approved": True, "summary": "โค้ดดูดี", "gaps": []}


fake_themis = types.ModuleType("agents.themis.agent")
fake_themis.review_code = _fake_review
fake_themis.advance_card = lambda key, stage: {"success": True}   # 5 Nov 2026: the board follows the chain
fake_themis.needs_ui = lambda key: False                             # 5 Nov 2026: Iris hand-off

orig_themis = sys.modules.get("agents.themis.agent")
orig_gates = rg.run_repo_gates
orig_diff = ch._hephaestus_diff
orig_mode = settings.THEMIS_GATE3_MODE
orig_merge = ch._merge_hephaestus_pr
orig_comment = ch._comment_on_hephaestus_pr

MERGED = []
COMMENTS = []

try:
    sys.modules["agents.themis.agent"] = fake_themis
    ch._hephaestus_diff = lambda key: "diff --git a/x b/x\n+line"
    ch._merge_hephaestus_pr = lambda key: (MERGED.append(key), True)[1]
    ch._comment_on_hephaestus_pr = lambda key, body: (COMMENTS.append((key, body, list(MERGED))), True)[1]
    # auto คือโหมดที่แรงที่สุด — ถ้านโยบายรั่ว มันจะ merge ให้เห็นตรงนี้
    settings.THEMIS_GATE3_MODE = "auto"

    print("== repo ที่ไม่ประกาศด่าน (declared=False) ==")
    rg.run_repo_gates = lambda ws, timeout=300, **kw: {"ok": True, "declared": False, "results": []}
    out = ch.on_code_ready_review({"payload": {"issue_key": "TEST-1", "mode": "auto"}})
    kinds = [e.get("type") or e.get("event") for e in (out or [])]
    check("ไม่ auto-merge แม้ reviewer จะ approve", not MERGED, "merged: %s" % MERGED)
    check("ไม่ยิง code.merged", not any("merged" in str(k) for k in kinds), kinds)

    print("\n== ข้อความต้องบอกวิธีแก้ ไม่ใช่แค่ว่าไม่ผ่าน ==")
    rep = rg.format_gate_report({"ok": True, "declared": False, "results": []})
    check("รายงานบอกว่าไม่มีไฟล์ประกาศด่าน", rg.GATES_FILE in rep, rep)
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                            "a2a", "choreography.py"), encoding="utf-8").read()
    branch = src.split('elif not gate_res["declared"]:', 1)[1].split("\n    if mode", 1)[0]
    check("สาขานี้ตั้ง approved=False", "approved = False" in branch)
    check("...และบอกวิธีแก้ด้วยชื่อไฟล์จริง", "GATES_FILE" in branch, branch[:200])
    check("...และพูดคำว่า pytest เป็นตัวอย่างคำสั่ง", "pytest" in branch)

    print("\n== repo ที่ประกาศแล้วและผ่าน ต้องไม่โดนลูกหลง ==")
    MERGED.clear()
    rg.run_repo_gates = lambda ws, timeout=300, **kw: {
        "ok": True, "declared": True,
        "results": [{"name": "pytest", "status": "passed", "output": ""}]}
    ch.on_code_ready_review({"payload": {"issue_key": "TEST-2", "mode": "auto"}})
    check("ยัง auto-merge ได้ตามปกติ", MERGED == ["TEST-2"], "merged: %s" % MERGED)
    rec = [c for c in COMMENTS if c[0] == "TEST-2"]
    check("auto-merge ทิ้งบันทึกไว้บน PR (AI merge แล้วคนตามดูทีหลัง)",
          rec and "APPROVE → merging" in rec[0][1] and ch.AI_MERGED_LABEL in rec[0][1], rec)
    check("...บันทึกโพสต์ก่อน merge (merge ล้มก็ยังมีบันทึก)", rec and rec[0][2] == [], rec)
    check("...และบอกว่า gates ของ repo ผ่าน", rec and "pytest" in rec[0][1], rec)
    rej = [c for c in COMMENTS if c[0] == "TEST-1"]
    check("auto ที่ไม่ merge ก็ทิ้งเหตุผลไว้บน PR", rej and "REJECT → not merged" in rej[0][1], rej)

    print("\n== PLRS ประกาศด่านแล้วจริงบนดิสก์ ==")
    plrs = os.path.join(settings.BASE_WORKSPACE_DIR, "PLRS-scaffold")
    if os.path.isdir(plrs):
        rg.run_repo_gates = orig_gates
        gates = rg.load_gates(plrs)
        check("PLRS-scaffold ประกาศด่านแล้ว (ไม่ใช่ศูนย์)", len(gates) > 0)
        check("...และทุกด่านมีคำสั่งรัน", all(g.get("run") for g in gates), gates)
    else:
        print("  SKIP  ไม่มี PLRS-scaffold บนเครื่องนี้")
finally:
    rg.run_repo_gates = orig_gates
    ch._hephaestus_diff = orig_diff
    ch._merge_hephaestus_pr = orig_merge
    ch._comment_on_hephaestus_pr = orig_comment
    settings.THEMIS_GATE3_MODE = orig_mode
    if orig_themis is not None:
        sys.modules["agents.themis.agent"] = orig_themis
    else:
        sys.modules.pop("agents.themis.agent", None)

print("\n✅ all checks passed" if not FAILURES else "\n❌ %d failed: %s" % (len(FAILURES), FAILURES))
sys.exit(1 if FAILURES else 0)
