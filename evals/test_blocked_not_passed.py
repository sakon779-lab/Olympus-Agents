# -*- coding: utf-8 -*-
"""SCRUM-64: รอบที่ 'ไม่ได้รัน' ห้ามถูกบันทึกว่าเทสผ่าน

เคสจริง (SCRUM-37, 25 ส.ค.): Artemis เจอ NO-CSV guard เลยหยุดอย่างถูกต้องและรายงานว่า
"BLOCKED: no test design CSV …" — ประโยคสุภาพที่ไม่มีเครื่องหมายว่าล้มเหลว `_ok()` ซึ่งถามแค่
"หน้าตาเหมือน error ไหม" จึงตอบว่าใช่ แล้ว chain บันทึก tests.passed ให้ชุดเทสที่ไม่เคยรัน
= เขียวที่ไม่ใช่หลักฐาน (กฎ Green Is Not Evidence)
"""
import os
import sys
import types

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["A2A_CHOREOGRAPHY"] = "off"

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import a2a.choreography as ch

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def run_with(artemis_result):
    fake = types.ModuleType("agents.artemis.agent")
    fake.run_artemis_task = lambda task, **kw: artemis_result
    prev = sys.modules.get("agents.artemis.agent")
    sys.modules["agents.artemis.agent"] = fake
    try:
        return ch.on_deploy_done({"payload": {"issue_key": "SCRUM-37"}})
    finally:
        if prev is not None:
            sys.modules["agents.artemis.agent"] = prev
        else:
            sys.modules.pop("agents.artemis.agent", None)


print("== รอบที่ถูกบล็อก -> tests.failed ==")
out = run_with("BLOCKED: no test design CSV at test_designs/SCRUM-37.csv — Athena must publish it "
               "before Artemis can run.")
check("blocked round -> tests.failed", [e["type"] for e in out] == ["tests.failed"])
check("...and the reason travels with the event", "BLOCKED" in out[0]["payload"]["summary"])

out = run_with("⛔ BLOCKED: workspace has no CSV")
check("already-marked blocked -> tests.failed", out[0]["type"] == "tests.failed")

out = run_with("Artemis STOPPED: the suite never ran because the deploy signal was stale")
check("stopped/never-ran wording -> tests.failed", out[0]["type"] == "tests.failed")

print("== รอบที่รันจริงและผ่าน -> tests.passed ==")
out = run_with("✅ Robot suite executed: 12/12 passed on http://localhost:8001")
check("real green run -> tests.passed", [e["type"] for e in out] == ["tests.passed"])
check("...carries its summary too", "12/12" in out[0]["payload"]["summary"])

print("== รอบที่รันแล้วแดง -> tests.failed (เหมือนเดิม) ==")
out = run_with("❌ Tests Failed:\n3 of 12 cases failed")
check("real red run -> tests.failed", out[0]["type"] == "tests.failed")

print("== ONODE-40: the headline decides, not a phrase deep in the report ==")
out = run_with("## ONODE-40 — delivered ✅\n\nPR: …/pull/284\n\n### What this card was\n"
               "ONODE-40 has no test design CSV of its own — it is a test-maintenance card.")
check("a delivered round that mentions 'no test design CSV' in its body is a pass", [e["type"] for e in out] == ["tests.passed"])

print("== ต้นทาง: Artemis ติดเครื่องหมายให้ summary ที่ถูกบล็อกเอง ==")
src = open(os.path.join(ROOT, "agents", "artemis", "agent.py"), encoding="utf-8").read()
check("artemis marks a blocked completion", 'BLOCKED\\b", str(result_summary)' in src
      or "BLOCKED" in src.split("if action == \"task_complete\"")[1][:900])
check("...so every reader sees a failure marker, not just the chain",
      "f\"⛔ {result_summary}\"" in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
