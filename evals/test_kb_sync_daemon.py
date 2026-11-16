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

# รากของ "ต้นที่ไฟล์นี้อยู่" ไม่ใช่ path ตายตัว — ของเดิมชี้ D:\Project\Olympus-Agents ตรงๆ
# ซึ่งเวลารันจาก worktree มันไป import โค้ดของ main checkout แปลว่า eval ผ่าน/ไม่ผ่าน
# โดยไม่เกี่ยวกับโค้ดที่เพิ่งแก้เลย ([[feedback-guard-evaluated-too-late]] คนละจังหวะ ที่นี่คือคนละต้น)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tempfile

import run_kb_sync as kb
# ถ้อยคำเขียวของ tool เป็นของ tool — eval ต้องยืมของจริงมาใช้ ไม่ใช่พิมพ์สตริงใหม่ให้ตัวเองผ่าน
from tools.check_contract_drift import CLEAN_PHRASE as CONTRACT_CLEAN
from tools.check_kb_coverage import CLEAN_PHRASE as COVERAGE_CLEAN
from tools.check_board_drift import CLEAN_PHRASE as BOARD_CLEAN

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
    if args == ["tools.check_contract_drift"]:
        return 0, f"CHECK — ตรวจ 49 ใบ · {CONTRACT_CLEAN}"
    if args[:1] == ["tools.sync_registered_code"]:
        return 0, "ONODE: ✅ Successfully synced 2 recently modified CODE files"
    if args[:1] == ["tools.check_kb_coverage"]:
        return 0, f"suites on QA main: 53\n{COVERAGE_CLEAN}"
    if args == ["tools.check_board_drift"]:
        return 0, f"delivered cards checked: 60\n{BOARD_CLEAN}"
    return 0, "✅ nothing to retire — every case in the KB still exists in a suite"


print("== รอบสะอาด: ครบสามจังหวะ ตามลำดับ + state file เขียว ==")
rep = kb.run_round(runner=runner_clean)
check("jira sync first, with lookback hours", CALLS[0][0] == "tools.sync_jira_pipeline")
check("status fix second (write mode)", CALLS[1] == ["tools.sync_ticket_status"])
check("both drift checks run in --check (report-only)",
      ["tools.sync_ticket_status", "--check"] in CALLS
      and any(c[0] == "tools.reconcile_retired_cases" and c[-1] == "--check" for c in CALLS))
check("code merged outside the chain is synced every round (SOB2)",
      any(c[0] == "tools.sync_registered_code" for c in CALLS) and rep["steps"]["code"]["ok"])
check("KB coverage is checked every round", rep["drift"]["kb_coverage"]["clean"])
check("contract drift sweep runs too (.olympus/contracts/ บน git ↔ row -DESIGN)",
      ["tools.check_contract_drift"] in CALLS)
check("contract drift clean", rep["drift"]["contract"]["clean"])
check("steps all ok", rep["ok"])
check("drift clean", rep["drift_clean"])
check("state file written", os.path.exists(kb.STATE_PATH))
saved = json.load(open(kb.STATE_PATH, encoding="utf-8"))
check("state file matches the report", saved["drift_clean"] is True and saved["ok"] is True)

print("== a coverage gap makes the round's drift unclean ==")


def runner_gap(args):
    if args[:1] == ["tools.check_kb_coverage"]:
        return 1, "  SOB2       no CodeNodes   D:/WorkSpace/x\n⚠️ kb coverage 1 gap(s) across 1 card(s)/project(s)"
    return runner_clean(args)


rep_gap = kb.run_round(runner=runner_gap)
check("a KB coverage gap → drift not clean", not rep_gap["drift"]["kb_coverage"]["clean"]
      and not rep_gap["drift_clean"])
check("...and it names the gap in the state the monitor reads", "SOB2" in rep_gap["drift"]["kb_coverage"]["tail"])

print("== the board is checked against git every round (ONODE sat at To Do for 3 days, 5 Nov) ==")
check("board drift is checked every round and clean here",
      ["tools.check_board_drift"] in CALLS and rep["drift"]["board"]["clean"])


def runner_board(args):
    if args == ["tools.check_board_drift"]:
        return 1, "delivered cards checked: 11\n  ONODE-12   To Do        contract on main, card not Done\n⚠️ board 1 drift"
    return runner_clean(args)


rep_board = kb.run_round(runner=runner_board)
check("a delivered card not Done → drift not clean, naming the card",
      not rep_board["drift"]["board"]["clean"] and not rep_board["drift_clean"]
      and "ONODE-12" in rep_board["drift"]["board"]["tail"])

print("== drift ตัดสินตามถ้อยคำจริง ไม่ใช่ rc อย่างเดียว ==")


def runner_drift(args):
    if args == ["tools.sync_ticket_status", "--check"]:
        return 0, "CHECK ONLY — postgres 3 stale, neo4j 1 stale (nothing written)"
    if args[:1] == ["tools.reconcile_retired_cases"]:
        return 0, "CHECK ONLY — 34 case(s), nothing written"
    return runner_clean(args)


def runner_contract_drift(args):
    if args == ["tools.check_contract_drift"]:
        # tool ออก 1 เมื่อเจอใบที่ไม่ตรง — PLRS-50 เจอจริง 29 ต.ค. 2026
        return 1, ("  ⚠️ PLRS-50: ไฟล์ไม่ตรงกับ KB — sections: error_contract, rules_code | "
                   "CHECK — ตรวจ 49 ใบ · contract 1 drift, 0 unpublished, 0 orphan")
    return runner_clean(args)


def runner_contract_crash(args):
    if args == ["tools.check_contract_drift"]:
        # ตรวจไม่ได้ (KB ล่ม) — ออก 2 และไม่มีถ้อยคำเขียว ต้องไม่ถูกนับเป็นเขียว
        return 2, "⛔ ตรวจไม่ได้: OperationalError: could not connect to server"
    return runner_clean(args)


rep = kb.run_round(runner=runner_contract_drift)
check("contract ไฟล์≠KB -> drift NOT clean", not rep["drift"]["contract"]["clean"])
check("...และรอบรวมไม่เขียว", not rep["drift_clean"])
rep = kb.run_round(runner=runner_contract_crash)
check("ตรวจ contract ไม่ได้ -> ไม่นับเป็นเขียว (ไม่ใช่ fail-open)",
      not rep["drift"]["contract"]["clean"])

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

print("== a step that runs out of time is a failed step, not a failed round (16 Nov 2026) ==")
# the code step hit the 1800 s limit six rounds in a row: the exception left run_round, so the
# drift checks never ran and no state was written — the watchdog only saw "no round for 3 h"
_orig_limit = kb.STEP_TIMEOUT_S
kb.STEP_TIMEOUT_S = 2
try:
    rc, out = kb._default_runner(["timeit", "-n", "1", "-r", "1", "import time; time.sleep(30)"])
finally:
    kb.STEP_TIMEOUT_S = _orig_limit
check("the real runner returns a verdict instead of raising", rc == kb.STEP_TIMED_OUT)
check("…and its text names the step and the limit", "timed out after 2s" in out and "timeit" in out)


def runner_code_times_out(args):
    if args[0] == "tools.sync_registered_code":
        return kb.STEP_TIMED_OUT, "⏱️ tools.sync_registered_code 2: timed out after 1800s"
    return runner_clean(args)


rep = kb.run_round(runner=runner_code_times_out)
check("the round finishes: the timed-out step is not ok, the others are",
      rep["steps"]["code"]["ok"] is False and rep["steps"]["jira"]["ok"] and rep["ok"] is False)
check("…the drift checks after it still ran", rep["drift"]["board"]["clean"] and rep["drift"]["kb_coverage"]["clean"])
check("…and the state says which step and why", "timed out" in rep["steps"]["code"]["tail"])
check("…the scheduler reads a red round (exit 1), not a crash (2)", kb.verdict_code(rep) == 1)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
