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

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
