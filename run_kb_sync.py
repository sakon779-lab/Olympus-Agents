# -*- coding: utf-8 -*-
"""KB sync daemon — เส้นสุดท้ายที่ยังต้องสั่งมือ (SCRUM-62): jira_knowledge + status + drift check

ภาพรวมสามเส้นของ KB sync และใครเป็นคน trigger:
- test (CSV/.robot → TestCase/TestScript):   auto ท้าย Artemis แล้ว (2026-08-04)
- code (CodeNode):                            auto ตอน code.merged แล้ว (on_code_merged_autosync)
                                              — โค้ดเข้าถึง main ทางเดียวคือ merge จึงไม่ต้อง poll
- jira_knowledge (Ticket + ความรู้จาก LLM):   ← ตัวนี้ยังมือ + status re-sync + drift check
                                                ไม่มีใครรันประจำ = drift เงียบ (เจอจริง 3 รอบ)

รอบละสามจังหวะ:
  1. sync_recent_tickets(lookback)   — การ์ดที่แก้ใน Jira ช่วงหลังเข้า KB (LLM ผ่าน Apollo/DeepSeek
                                       — ไม่ต้องรอ RunPod แล้ว จุดที่เคยทำให้เลื่อนตลอดหายไป)
  2. sync_ticket_status (fix)        — status ทุกใบตามความจริง Jira (ไม่ใช้ LLM, idempotent)
  3. drift check (--check ทั้งคู่)    — sync_ticket_status + reconcile_retired_cases รายงานอย่างเดียว

state เขียนลง logs/kb_sync_state.json ทุกรอบ → gateway /ops/status อ่านไปโชว์ chip บน monitor
(mtime = last run, drift flag = เขียว/แดง)

    python run_kb_sync.py          # เฝ้าไปเรื่อยๆ (ทุก KB_SYNC_INTERVAL_S — default 30 นาที)
    python run_kb_sync.py --once   # รอบเดียวจบ (ใช้กับ scheduler ภายนอก)
"""
import json
import os
import re
import sys
import time
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import core.network_fix  # noqa: F401
from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(ROOT, "logs", "kb_sync_state.json")
INTERVAL_S = int(os.getenv("KB_SYNC_INTERVAL_S", "1800"))
LOOKBACK_H = int(os.getenv("KB_SYNC_LOOKBACK_H", "2"))
QA_REPO = os.getenv("KB_SYNC_QA_REPO", r"D:\WorkSpace\qa-automation-repo_Artemis")


def _default_runner(args: list) -> tuple:
    """รัน tool เป็น subprocess (ตาม usage ที่ tool ประกาศเอง) → (rc, tail_of_output)"""
    import subprocess
    r = subprocess.run([sys.executable, "-m"] + args, cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", timeout=1800)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    return r.returncode, out[-2000:]


def run_round(runner=_default_runner) -> dict:
    """หนึ่งรอบ sync+check — คืน state dict (แยก runner ไว้ให้ eval ยิงแบบไม่แตะระบบจริง)"""
    report = {"at": datetime.now().isoformat(timespec="seconds"), "steps": {}, "drift": {}}

    rc, out = runner(["tools.sync_jira_pipeline", str(LOOKBACK_H)])  # positional: lookback hours
    report["steps"]["jira"] = {"ok": rc == 0, "tail": out[-400:]}

    rc, out = runner(["tools.sync_ticket_status"])
    report["steps"]["status"] = {"ok": rc == 0, "tail": out[-400:]}

    # ถ้อยคำ report คือ contract ของ tool แต่ละตัว — เทียบตรงตัว ไม่เดา keyword กว้างๆ
    rc, out = runner(["tools.sync_ticket_status", "--check"])
    clean = rc == 0 and bool(re.search(r"postgres 0 stale, neo4j 0 stale", out))
    report["drift"]["status"] = {"clean": clean, "tail": out[-400:]}

    rc, out = runner(["tools.reconcile_retired_cases", QA_REPO, "--check"])
    clean = rc == 0 and "nothing to retire" in out
    report["drift"]["retired"] = {"clean": clean, "tail": out[-400:]}

    report["ok"] = all(s["ok"] for s in report["steps"].values())
    report["drift_clean"] = all(d["clean"] for d in report["drift"].values())
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    return report


def main(once: bool = False):
    from core.daemon_lock import acquire, holder, release
    if not acquire("kb_sync"):
        print(f"⛔ kb sync daemon already running (pid {holder('kb_sync')})", flush=True)
        return
    try:
        print(f"🔄 KB sync daemon — every {INTERVAL_S}s, lookback {LOOKBACK_H}h "
              f"(state: {STATE_PATH})", flush=True)
        while True:
            t0 = time.time()
            try:
                rep = run_round()
                mark = "✅" if rep["ok"] and rep["drift_clean"] else "⚠️"
                print(f"{mark} round done in {time.time()-t0:.0f}s — "
                      f"steps ok={rep['ok']} drift clean={rep['drift_clean']}", flush=True)
            except Exception as e:
                print(f"❌ round failed: {e}", flush=True)
            if once:
                return
            time.sleep(INTERVAL_S)
    finally:
        release("kb_sync")


if __name__ == "__main__":
    main(once="--once" in sys.argv)
