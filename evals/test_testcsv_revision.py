# -*- coding: utf-8 -*-
"""gate 2 REJECT ต้องส่ง gaps กลับให้ Athena แก้ — เหมือน gate 1 (Prometheus) และ gate 3 (Hephaestus)

เจอโดย tools/aidlc_map.py วันแรกที่มี role file (1 พ.ย. 2026): testcsv.rejected เป็น rejection เดียวที่
log แล้วจบ การ์ดที่ test design โดนตีกลับจึงหยุดเงียบ ไม่มีใครถูกสั่งให้แก้

    python evals/test_testcsv_revision.py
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

FAILURES = []


def check(name, condition, extra=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  {extra}" if not condition else ""))
    if not condition:
        FAILURES.append(name)


GAPS = ["error 'Lot is full' has no Negative case", "boundary capacity=0 not exercised"]
TASKS = []
fake = types.ModuleType("agents.athena.agent")
fake.run_athena_task = lambda task, **kw: TASKS.append(task) or "✅ TASK COMPLETE"
orig = sys.modules.get("agents.athena.agent")
sys.modules["agents.athena.agent"] = fake
try:
    print("== REJECT ครั้งแรก -> design.approved พร้อม gaps, revision 1 ==")
    out = ch.on_testcsv_rejected({"payload": {"issue_key": "PLRS-9", "gaps": GAPS,
                                              "summary": "coverage gaps", "revision": 0}})
    check("one follow-up event", len(out) == 1, out)
    check("it goes back to Athena (design.approved)", out and out[0]["type"] == "design.approved", out)
    check("gaps and revision carried", out and out[0]["payload"]["gaps"] == GAPS
          and out[0]["payload"]["revision"] == 1)
    check("design.approved is handled only by Athena (no Hephaestus rebuild)",
          [h.__name__ for h in ch.CHOREOGRAPHY["design.approved"]] == ["on_design_approved_athena"])

    print("== Athena รอบแก้ได้ gaps ใน task และส่ง revision ต่อ ==")
    res = ch.on_design_approved_athena(out[0])
    check("Athena ran once", len(TASKS) == 1)
    check("task says REVISION and lists every gap", TASKS and "THIS IS A REVISION" in TASKS[0]
          and all(g in TASKS[0] for g in GAPS), TASKS[:1])
    check("testcsv.ready carries the revision", res and res[0]["type"] == "testcsv.ready"
          and res[0]["payload"]["revision"] == 1, res)

    print("== เกินเพดาน -> หยุดให้คนตัดสิน ==")
    TASKS.clear()
    out = ch.on_testcsv_rejected({"payload": {"issue_key": "PLRS-9", "gaps": GAPS,
                                              "summary": "still", "revision": ch.MAX_TEST_REVISIONS}})
    check("no further revision", out == [] and TASKS == [], out)

    print("== รอบแรกปกติ (ไม่มี gaps) task ไม่เปลี่ยน ==")
    ch.on_design_approved_athena({"payload": {"issue_key": "PLRS-9"}})
    check("first round has no REVISION text", TASKS and "REVISION" not in TASKS[-1])
finally:
    if orig is not None:
        sys.modules["agents.athena.agent"] = orig
    else:
        sys.modules.pop("agents.athena.agent", None)

print()
if FAILURES:
    print("❌ %d failed: %s" % (len(FAILURES), FAILURES))
    sys.exit(1)
print("✅ all checks passed")
