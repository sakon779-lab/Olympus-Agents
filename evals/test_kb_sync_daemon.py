# -*- coding: utf-8 -*-
"""SCRUM-62: KB sync daemon — รอบหนึ่งต้องรันครบสามจังหวะ ตัดสิน drift ตาม contract ของ tool

หลัก: จังหวะ = jira sync (LLM) → status fix (no LLM) → drift check สองตัว (report-only);
drift ตัดสินจากถ้อยคำจริงของ tool ไม่ใช่ keyword เดา; state file เขียนทุกครั้งให้ /ops/status อ่าน
"""
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")

import tempfile

import run_kb_sync as kb

# eval ห้ามเขียนทับ state จริง — monitor chip อ่านไฟล์นั้นอยู่ (เผลอทำมาแล้วหนึ่งรอบ)
kb.STATE_PATH = os.path.join(tempfile.mkdtemp(prefix="kb_sync_eval_"), "state.json")

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


CALLS = []


def runner_clean(args):
    CALLS.append(args)
    if args[:1] == ["tools.sync_jira_pipeline"]:
        return 0, "synced 3 tickets"
    if args == ["tools.sync_ticket_status"]:
        return 0, "✅ status refreshed — postgres 2, neo4j 2"
    if args == ["tools.sync_ticket_status", "--check"]:
        return 0, "CHECK ONLY — postgres 0 stale, neo4j 0 stale (nothing written)"
    return 0, "✅ nothing to retire — every case in the KB still exists in a suite"


print("== รอบสะอาด: ครบสามจังหวะ ตามลำดับ + state file เขียว ==")
rep = kb.run_round(runner=runner_clean)
check("jira sync first, with lookback hours", CALLS[0][0] == "tools.sync_jira_pipeline")
check("status fix second (write mode)", CALLS[1] == ["tools.sync_ticket_status"])
check("both drift checks run in --check (report-only)",
      CALLS[2] == ["tools.sync_ticket_status", "--check"] and CALLS[3][-1] == "--check")
check("steps all ok", rep["ok"])
check("drift clean", rep["drift_clean"])
check("state file written", os.path.exists(kb.STATE_PATH))
saved = json.load(open(kb.STATE_PATH, encoding="utf-8"))
check("state file matches the report", saved["drift_clean"] is True and saved["ok"] is True)

print("== drift ตัดสินตามถ้อยคำจริง ไม่ใช่ rc อย่างเดียว ==")


def runner_drift(args):
    if args == ["tools.sync_ticket_status", "--check"]:
        return 0, "CHECK ONLY — postgres 3 stale, neo4j 1 stale (nothing written)"
    if args[:1] == ["tools.reconcile_retired_cases"]:
        return 0, "CHECK ONLY — 34 case(s), nothing written"
    return runner_clean(args)


CALLS.clear()
rep = kb.run_round(runner=runner_drift)
check("stale statuses -> drift NOT clean", not rep["drift"]["status"]["clean"])
check("retired cases pending -> drift NOT clean", not rep["drift"]["retired"]["clean"])
check("overall drift_clean false", not rep["drift_clean"])
check("...but steps themselves still ok (sync ran fine)", rep["ok"])

print("== sync พัง -> ok=false แต่รอบไม่ล่ม (state ยังถูกเขียน) ==")


def runner_broken(args):
    if args[:1] == ["tools.sync_jira_pipeline"]:
        return 1, "Error: DeepSeek 429"
    return runner_clean(args)


rep = kb.run_round(runner=runner_broken)
check("failed jira sync -> ok=false", not rep["ok"])
check("state file still written for the monitor", json.load(open(kb.STATE_PATH, encoding="utf-8"))["ok"] is False)

# SCRUM-65: "ข้อมูลเข้าครบ" กับ "ถามแล้วเจอ" เป็นคนละสัญญาณ — MVPitch เข้ากราฟครบ 1,478 โหนด
# แล้วคำถามครึ่งหนึ่งยังตอบไม่ได้ ถ้าใช้สัญญาณเดียวกันคุมทั้งสองเรื่อง อาการนั้นจะไม่มีใครเห็น
print("== probe คุณภาพการค้น: เป็นสัญญาณของตัวเอง ไม่ปนกับ sync ==")
orig_probe = kb.run_probe

kb.run_probe = lambda: {"at": "2026-08-26T00:00:00", "asked": 18, "scored": 16,
                        "passed": 16, "bleed": 0, "missed": [], "bleed_q": [], "clean": True}
rep = kb.run_round(runner=runner_clean, with_probe=True)
check("probe result lands in the state file", rep["probe"]["clean"] is True)
check("...and is reported separately from steps/drift",
      "probe" in rep and rep["ok"] and rep["drift_clean"])

kb.run_probe = lambda: {"at": "2026-08-26T00:00:00", "asked": 18, "scored": 16,
                        "passed": 12, "bleed": 2, "missed": ["q1"], "bleed_q": ["q2"],
                        "clean": False}
rep = kb.run_round(runner=runner_clean, with_probe=True)
check("a failing probe does NOT mark the sync round failed (คนละเรื่องกัน)",
      rep["ok"] and rep["drift_clean"] and rep["probe"]["clean"] is False)
check("cross-project bleed is carried out for the chip", rep["probe"]["bleed"] == 2)


def probe_boom():
    raise RuntimeError("Neo4j unreachable")


kb.run_probe = probe_boom
rep = kb.run_round(runner=runner_clean, with_probe=True)
check("probe ล่ม -> บันทึกเป็น error ไม่ใช่ทำรอบ sync ล่มตาม",
      rep["probe"].get("error") and rep["ok"])
check("...and clean is None, not False (วัดไม่ได้ ไม่เท่ากับวัดแล้วตก)",
      rep["probe"]["clean"] is None)

rep = kb.run_round(runner=runner_clean)
check("ไม่สั่ง probe ก็ไม่ยิง (รอบปกติไม่ต้องจ่ายค่า embedding ทุกครึ่งชั่วโมง)",
      "probe" not in rep)
kb.run_probe = orig_probe

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
