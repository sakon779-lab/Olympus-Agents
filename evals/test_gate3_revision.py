# -*- coding: utf-8 -*-
"""SCRUM-64: gate 3 REJECT ต้องส่ง gaps กลับให้ Hephaestus แก้ (เหมือน gate 1) ไม่ใช่แค่ log

เดิม: gate 1 rejected → Prometheus ได้ gaps ไปแก้ต่อ; gate 3 rejected → log แล้วจบ
ผล (SCRUM-37 รอบ 14): โค้ดถูกทั้งหมด reviewer บอกชัดว่าขาดเทสสองเคส แต่ไม่มีใครรับไปทำ
รอบถัดไปเริ่มจากศูนย์ใหม่ทั้งใบ
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")
os.environ["A2A_CHOREOGRAPHY"] = "off"

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import a2a.choreography as ch

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


GAPS = ["contract example total_spend=20000 has no test", "total_spend=49999 has no test"]
TASKS = []


class FakeHeph:
    """แทน agents.hephaestus.agent — จดคำสั่งที่ถูกส่งมา"""

    @staticmethod
    def run_hephaestus_task(task, **kw):
        TASKS.append(task)
        return "✅ MISSION ACCOMPLISHED"


import types

fake_mod = types.ModuleType("agents.hephaestus.agent")
fake_mod.run_hephaestus_task = FakeHeph.run_hephaestus_task
orig_mod = sys.modules.get("agents.hephaestus.agent")
orig_diff = ch._hephaestus_diff
orig_mode = settings.THEMIS_GATE3_MODE
try:
    sys.modules["agents.hephaestus.agent"] = fake_mod
    ch._hephaestus_diff = lambda key: "diff --git a/x b/x\n+fixed"
    settings.THEMIS_GATE3_MODE = "auto"

    print("== REJECT ครั้งแรก -> ส่งกลับให้แก้ + ยิง code.ready รอบใหม่ ==")
    out = ch.on_code_rejected({"payload": {"issue_key": "SCRUM-37", "gaps": GAPS,
                                           "summary": "missing boundary tests", "revision": 0}})
    check("a revision round was dispatched", len(TASKS) == 1)
    check("the reviewer's gaps are in the task", all(g in TASKS[0] for g in GAPS))
    check("told to stay on the same branch", "SAME branch" in TASKS[0])
    check("told to judge cases against the contract's worked_examples",
          "worked_examples" in TASKS[0])
    check("re-enters gate 3", [e["type"] for e in out] == ["code.ready"])
    check("revision counter advanced", out[0]["payload"]["revision"] == 1)

    print("== REJECT รอบสอง -> หยุด ให้คนตัดสิน (กันวนไม่รู้จบ) ==")
    TASKS.clear()
    out = ch.on_code_rejected({"payload": {"issue_key": "SCRUM-37", "gaps": GAPS,
                                           "summary": "still not happy", "revision": 1}})
    check("no second auto-revision", TASKS == [] and out == [])

    print("== REJECT ที่ไม่มี gaps -> ไม่มีอะไรให้แก้ หยุด ==")
    out = ch.on_code_rejected({"payload": {"issue_key": "SCRUM-37", "gaps": [],
                                           "summary": "vague", "revision": 0}})
    check("empty gaps -> no dispatch", TASKS == [] and out == [])

    print("== รอบแก้ที่จบไม่สะอาด -> ไม่ยิง gate 3 ต่อ ==")
    fake_mod.run_hephaestus_task = lambda task, **kw: "❌ Stalled"
    out = ch.on_code_rejected({"payload": {"issue_key": "SCRUM-37", "gaps": GAPS,
                                           "summary": "x", "revision": 0}})
    check("failed revision -> no code.ready", out == [])
finally:
    ch._hephaestus_diff = orig_diff
    settings.THEMIS_GATE3_MODE = orig_mode
    if orig_mod is not None:
        sys.modules["agents.hephaestus.agent"] = orig_mod
    else:
        sys.modules.pop("agents.hephaestus.agent", None)

print("== skill: อ้างได้เฉพาะสิ่งที่สัญญาระบุ + gaps ใส่เฉพาะข้อบกพร่อง ==")
skill = open(r"D:\Project\Olympus-Agents\agents\themis\skills\40-code-review.md", encoding="utf-8").read()
check("skill demands the cited value comes from the contract", "Cite only what the contract says" in skill)
check("...counts edge_cases as contract material", "edge_cases" in skill)
check("...and forbids the satisfied-checklist that sank round 15", "not a checklist" in skill)

print("== _judge: บรรทัด 'ผ่านแล้ว' ต้องไม่ถูกนับเป็น gap ==")
from agents.themis.agent import _is_satisfied_note

check("a satisfied walkthrough line is not a gap",
      _is_satisfied_note("Contract edge_case: 4999.99 -> Bronze. This is satisfied; no gap."))
check("a real violation stays a gap",
      not _is_satisfied_note("The change is missing a test for total_spend=20000."))
check("mixed line that names a miss stays a gap",
      not _is_satisfied_note("Boundary 5000 is satisfied, but 20000 is missing a test."))
check("None is safe", _is_satisfied_note(None) is False)
# แซนด์วิช: ขึ้นต้นเหมือนตำหนิ ปิดท้ายว่าผ่าน — ข้อสรุปอยู่ที่ประโยคสุดท้าย (re-review 13:11)
check("violation-sounding opener that concludes 'No gap' is not a gap",
      _is_satisfied_note("The change does not implement the contract's endpoint path: contract "
                         "specifies GET /api/v1/users/{user_id}/loyalty, but the router is "
                         "registered with prefix '/api/v1/users' and route '/{user_id}/loyalty', "
                         "which is correct. No gap."))
check("...but a line that CONCLUDES with the miss stays a gap",
      not _is_satisfied_note("The router prefix is satisfied; however the 20000 boundary has no "
                             "test, so this case is missing."))

print("== REJECT ที่ไม่มี gap เหลือเลย -> ถามซ้ำครั้งเดียวให้ตอบตรงกับหลักฐานตัวเอง ==")
import agents.themis.agent as ta

CALLS = []


def make_llm(answers):
    def _llm(messages, **kw):
        CALLS.append(messages[0]["content"])
        return answers[min(len(CALLS) - 1, len(answers) - 1)]
    return _llm


orig_q = ta.query_qwen_with_retry
try:
    # รอบแรก REJECT แต่ gaps เป็นบรรทัด 'ผ่านแล้ว' ทั้งหมด → ถามซ้ำ → ได้ APPROVE
    ta.query_qwen_with_retry = make_llm([
        '{"gaps": ["Endpoint path — this is correct. No gap."], "verdict": "REJECT", "summary": "no violations found"}',
        '{"gaps": [], "verdict": "APPROVE", "summary": "implements the contract"}',
    ])
    CALLS.clear()
    res = ta._judge("criteria", "ctx")
    check("unexplained REJECT is re-asked once", len(CALLS) == 2)
    check("...the re-ask says the previous answer was inconsistent",
          "INCONSISTENT" in CALLS[1])
    check("...and a consistent APPROVE is honoured", res["verdict"] == "APPROVE")

    # ถามซ้ำแล้วยังยืน REJECT โดยไม่มี gap → คง REJECT (fail closed) แต่ติดป้ายว่าไม่มีเหตุผล
    ta.query_qwen_with_retry = make_llm([
        '{"gaps": [], "verdict": "REJECT", "summary": "nope"}',
    ])
    CALLS.clear()
    res = ta._judge("criteria", "ctx")
    check("still-unexplained REJECT stays REJECT", res["verdict"] == "REJECT")
    check("...and is labelled unexplained", "unexplained" in res["summary"])
    check("...asked exactly once more, never looping", len(CALLS) == 2)

    # REJECT ที่มี gap จริง → ไม่ถามซ้ำ
    ta.query_qwen_with_retry = make_llm([
        '{"gaps": ["total_spend=20000 has no test"], "verdict": "REJECT", "summary": "missing test"}',
    ])
    CALLS.clear()
    res = ta._judge("criteria", "ctx")
    check("a REJECT with real evidence is not re-asked", len(CALLS) == 1 and res["verdict"] == "REJECT")
finally:
    ta.query_qwen_with_retry = orig_q

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
