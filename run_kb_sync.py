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
  3. drift check (รายงานอย่างเดียว)   — sync_ticket_status + reconcile_retired_cases (--check)
                                       + check_contract_drift: design contract ไฟล์↔KB ทุกใบ
                                       (ด่านตอนอ่านจับได้เฉพาะใบที่มีคนหยิบ ใบที่ยังไม่ถูกหยิบเงียบ)

state เขียนลง logs/kb_sync_state.json ทุกรอบ → gateway /ops/status อ่านไปโชว์ chip บน monitor
(mtime = last run, drift flag = เขียว/แดง)

    python run_kb_sync.py          # เฝ้าไปเรื่อยๆ (ทุก KB_SYNC_INTERVAL_S — default 30 นาที)
    python run_kb_sync.py --once   # รอบเดียวจบ ยิง probe เสมอ (เช็คด้วยมือ)
    python run_kb_sync.py --scheduled          # one round for an external scheduler (Jenkins job
                                               # Olympus-KB-Sync): probe only when one is due, and
                                               # the exit code IS the verdict — 0 clean · 3 drift
                                               # or probe unclean (Jenkins: UNSTABLE) · 1 a step
                                               # failed or the lock is held · 2 the round crashed
    python run_kb_sync.py --security-nightly   # the red-team nightly, in the foreground (its own job)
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
    # The child must WRITE UTF-8 too: on a Thai-locale Windows console its stdout is cp874, so
    # the first emoji in a log line killed the Jira step ('charmap' codec can't encode '✅')
    # and decoding that output as UTF-8 killed the round — the daemon then sat dead from
    # 26 Aug to 3 Nov 2026 without anyone noticing. errors="replace": a log line is never fatal.
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run([sys.executable, "-m"] + args, cwd=ROOT, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=STEP_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        # A step that runs out of time is a FAILED STEP, not a failed round. 16 Nov 2026: the code
        # step hit this limit six rounds in a row; the exception left run_round, so no drift check
        # ran, no state was written (the watchdog saw "no round for 3 h") and the reason was one
        # line in a Jenkins console. The round goes on and the state names the step.
        def _text(b):
            return b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")
        out = (_text(e.stdout) + _text(e.stderr)).strip()
        return STEP_TIMED_OUT, (out[-1600:] + f"\n⏱️ {' '.join(args)}: timed out after {STEP_TIMEOUT_S}s "
                                              f"and was stopped — the rest of the round went on").strip()
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    return r.returncode, out[-2000:]


STEP_TIMEOUT_S = int(os.getenv("KB_SYNC_STEP_TIMEOUT_S", "1800"))
STEP_TIMED_OUT = 124          # the conventional "timed out" exit code


PROBE_EVERY_N = int(os.getenv("KB_PROBE_EVERY_N", "4"))   # 4 รอบ × 30 นาที = ทุก 2 ชม.


def probe_due(prev: dict, now: datetime) -> bool:
    """A scheduled round probes when the last probe is PROBE_EVERY_N rounds old — the loop daemon
    counted rounds in memory, a scheduler starts a fresh process every time (11 Nov 2026: --once
    probed on EVERY run, 16 Apollo questions every 30 min instead of every 2 h). Ten minutes of
    slack: a timer's H/30 jitter must not push a due probe to the round after."""
    last = prev.get("probe_at") or (prev.get("probe") or {}).get("at")
    if not last:
        return True
    try:
        age = (now - datetime.fromisoformat(last)).total_seconds()
    except (TypeError, ValueError):
        return True
    return age >= PROBE_EVERY_N * INTERVAL_S - 600


def verdict_code(rep: dict) -> int:
    """The exit code a scheduler reads: 0 clean · 3 drift/probe unclean · 1 a step failed."""
    if not rep.get("ok"):
        return 1
    if not rep.get("drift_clean") or (rep.get("probe") or {}).get("clean") is False:
        return 3
    return 0


def run_probe() -> dict:
    """ยิงคำถามชุดเดียวกับ evals/kb_retrieval_probe กับกราฟจริง

    sync สำเร็จ ไม่ได้แปลว่าค้นเจอ — สามเส้นข้างบนตอบแค่ว่า "ข้อมูลเข้าไปครบมั้ย" ส่วนตัวนี้ตอบว่า
    "ถามแล้วได้ของที่ควรได้มั้ย" ซึ่งเป็นคนละคำถาม และเป็นคำถามที่ agent เจอจริงทุกวัน
    วัดจริง 25 ส.ค.: ข้อมูล MVPitch เข้ากราฟครบ 1,478 โหนด แต่คำถามครึ่งหนึ่งตอบไม่ได้อยู่ดี

    ใช้โมดูล eval ตัวเดียวกันโดยตั้งใจ — ถ้าแยกชุดคำถามเป็นสองที่ มันจะ drift ออกจากกันเงียบๆ
    fail-open: probe ล้ม (กราฟ/embedding ล่ม) ไม่ทำให้รอบ sync กลายเป็นล้มเหลว
    """
    from evals.kb_retrieval_probe import run as probe_run
    rows = probe_run()
    scored = [r for r in rows if r["hit"] is not None]
    bleed = [r["q"] for r in rows
             if [t for t in r["all_tickets"] if not t.startswith(r["scope"].split("-")[0] + "-")]]
    missed = [r["q"] for r in scored if not r["hit"]]
    return {"at": datetime.now().isoformat(timespec="seconds"),
            "asked": len(rows), "scored": len(scored),
            "passed": len(scored) - len(missed),
            "bleed": len(bleed), "missed": missed[:5], "bleed_q": bleed[:5],
            "clean": not missed and not bleed}


MAX_CATCHUP_H = int(os.getenv("KB_SYNC_MAX_CATCHUP_H", "336"))   # 14 days


def _previous_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def lookback_for(step: str, prev: dict, now: datetime) -> int:
    """Hours a windowed step must look back: since that step last SUCCEEDED, not a fixed 2 h.
    10 Nov 2026: the daemon had been dead four days (6 Nov 03:47 → found by hand) and its first
    round back would have read only the last 2 h of Jira and git — everything merged or edited
    while it was down would never have reached the KB. A step that failed last round keeps its
    older mark, so a failure is caught up too. No previous state (a fresh machine) = LOOKBACK_H;
    the catch-up is capped at KB_SYNC_MAX_CATCHUP_H."""
    last = (prev.get("last_ok") or {}).get(step)
    if not last and (prev.get("steps") or {}).get(step, {}).get("ok"):
        last = prev.get("at")                       # state written before last_ok existed
    if not last:
        return LOOKBACK_H
    try:
        gap_h = (now - datetime.fromisoformat(last)).total_seconds() / 3600
    except (TypeError, ValueError):
        return LOOKBACK_H
    import math
    return max(LOOKBACK_H, min(MAX_CATCHUP_H, math.ceil(gap_h) + 1))


# steps that read a window of time: each looks back to its own last success (lookback_for)
WINDOWED = ("jira", "code", "cycle")


def run_round(runner=_default_runner, with_probe: bool = False, now: datetime = None) -> dict:
    """หนึ่งรอบ sync+check — คืน state dict (แยก runner ไว้ให้ eval ยิงแบบไม่แตะระบบจริง)"""
    now = now or datetime.now()
    prev = _previous_state()
    report = {"at": now.isoformat(timespec="seconds"), "steps": {}, "drift": {},
              "lookback_h": {s: lookback_for(s, prev, now) for s in WINDOWED}}

    rc, out = runner(["tools.sync_jira_pipeline", str(report["lookback_h"]["jira"])])  # positional: hours
    report["steps"]["jira"] = {"ok": rc == 0, "tail": out[-400:]}

    rc, out = runner(["tools.sync_ticket_status"])
    report["steps"]["status"] = {"ok": rc == 0, "tail": out[-400:]}

    # status transitions of the cards whose status changed since this step last succeeded → the
    # cycle-time / velocity panels and Apollo's SQL (OLY-68: nothing had run it since March)
    rc, out = runner(["tools.sync_status_history", "--since-hours", str(report["lookback_h"]["cycle"])])
    report["steps"]["cycle"] = {"ok": rc == 0, "tail": out[-400:]}

    # code merged OUTSIDE the chain (SOB2's own session, a person's hand) has no code.merged
    # event to ride on — every registered project's recent main is ingested here instead
    rc, out = runner(["tools.sync_registered_code", str(report["lookback_h"]["code"])])
    report["steps"]["code"] = {"ok": rc == 0, "tail": out[-400:]}

    # published advisories against what our projects ship (OLY-48). A quiet round reads a few KB
    # of OSV's change list and asks nothing; exit 3 = new exposures — the step worked, the report
    # names them; exit 1 = the world or a repo could not be read (never "nothing new")
    rc, out = runner(["tools.vuln_watch"])
    report["steps"]["vuln"] = {"ok": rc in (0, 3), "new": rc == 3, "tail": out[-400:]}

    # a chain a spent provider balance stopped resumes when the provider answers (OLY-59: ONODE-107
    # sat in To Do after DeepSeek's 402 on 29 Dec until a person asked what was left)
    rc, out = runner(["core.chain_pause", "--resume"])
    report["steps"]["paused"] = {"ok": rc == 0, "tail": out[-400:]}

    # every card's trace page (Jira → contract → tests → results → cost) on /cards, rewritten when
    # the card has new activity (OLY-65). Read only; never runs tests.
    rc, out = runner(["tools.trace_card", "--refresh"])
    report["steps"]["trace"] = {"ok": rc == 0, "tail": out[-400:]}

    # the home page's PRs waiting for a person (needs-human-review / ai-merged / review-problem):
    # the gateway holds no GitHub token, so the host writes logs/hub/github.json here (OLY-66)
    rc, out = runner(["a2a.hub", "--github"])
    report["steps"]["hub"] = {"ok": rc == 0, "tail": out[-400:]}

    # ถ้อยคำ report คือ contract ของ tool แต่ละตัว — เทียบตรงตัว ไม่เดา keyword กว้างๆ
    rc, out = runner(["tools.sync_ticket_status", "--check"])
    clean = rc == 0 and bool(re.search(r"postgres 0 stale, neo4j 0 stale", out))
    report["drift"]["status"] = {"clean": clean, "tail": out[-400:]}

    rc, out = runner(["tools.reconcile_retired_cases", QA_REPO, "--check"])
    clean = rc == 0 and "nothing to retire" in out
    report["drift"]["retired"] = {"clean": clean, "tail": out[-400:]}

    # spec ของการ์ดอยู่สองที่ (.olympus/contracts/ บน git ของโปรเจกต์ กับ row <TICKET>-DESIGN ที่ agent อ่าน)
    # ถ้อยคำที่ตัดสินว่าเขียว import มาจาก tool เองโดยตั้งใจ — ถ้าก๊อปสตริงมาวางไว้ที่นี่ด้วย
    # ตัวที่สองก็จะกลายเป็นลิสต์ที่ไม่ตามอีกใบ ซึ่งเป็นบั๊กชนิดเดียวกับที่ด่านนี้มีไว้จับ
    from tools.check_contract_drift import CLEAN_PHRASE as _CONTRACT_CLEAN
    rc, out = runner(["tools.check_contract_drift"])
    clean = rc == 0 and _CONTRACT_CLEAN in out
    report["drift"]["contract"] = {"clean": clean, "tail": out[-400:]}

    # does the KB know what has SHIPPED? Nobody on the chain's critical path reads CodeNodes,
    # TestScripts or last_status, so when every way into them broke nothing failed (ONODE:
    # 5 cards, all three empty, found only by asking a question). Delivered = git, not the KB.
    from tools.check_kb_coverage import CLEAN_PHRASE as _COVERAGE_CLEAN
    rc, out = runner(["tools.check_kb_coverage", QA_REPO])
    clean = rc == 0 and _COVERAGE_CLEAN in out
    report["drift"]["kb_coverage"] = {"clean": clean, "tail": out[-400:]}

    # does the BOARD say what git says? The status check above compares the KB with Jira — two
    # copies wrong the same way agree. Every ONODE card delivered 2-5 Nov read "To Do" for three
    # days and this round said "clean" (5 Nov 2026). Delivered = the contract on origin/main.
    from tools.check_board_drift import CLEAN_PHRASE as _BOARD_CLEAN
    rc, out = runner(["tools.check_board_drift"])
    clean = rc == 0 and _BOARD_CLEAN in out
    report["drift"]["board"] = {"clean": clean, "tail": out[-400:]}

    if with_probe:
        try:
            report["probe"] = run_probe()
        except Exception as e:                                # noqa: BLE001
            report["probe"] = {"error": str(e)[:200], "clean": None,
                               "at": datetime.now().isoformat(timespec="seconds")}

    # when the last probe ran — a scheduled round (a fresh process) decides from this
    report["probe_at"] = (((report.get("probe") or {}).get("at") if with_probe else None)
                          or prev.get("probe_at") or (prev.get("probe") or {}).get("at"))
    # when each windowed step last succeeded — the next round's lookback starts there
    report["last_ok"] = {s: (report["at"] if report["steps"][s]["ok"]
                             else (prev.get("last_ok") or {}).get(s)
                             or ((prev.get("steps") or {}).get(s, {}).get("ok") and prev.get("at")) or None)
                         for s in WINDOWED}
    report["ok"] = all(s["ok"] for s in report["steps"].values())
    report["drift_clean"] = all(d["clean"] for d in report["drift"].values())
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    return report


SECURITY_NIGHTLY_HOUR = int(os.getenv("SECURITY_NIGHTLY_HOUR", "2"))   # local hour, -1 = never
_NIGHTLY_MARK = os.path.join(ROOT, "logs", "security", "nightly_last.txt")


def maybe_start_security_nightly(now=None, spawn=None) -> bool:
    """Once a day, at/after SECURITY_NIGHTLY_HOUR, start tools.security_nightly in its own process
    and return at once — a red-team sweep takes minutes and must not hold up the next sync round.
    The day is marked BEFORE starting, so a crashing nightly is not restarted every 30 minutes."""
    now = now or datetime.now()
    if SECURITY_NIGHTLY_HOUR < 0 or now.hour < SECURITY_NIGHTLY_HOUR:
        return False
    today = now.strftime("%Y-%m-%d")
    try:
        if open(_NIGHTLY_MARK, encoding="utf-8").read().strip() == today:
            return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(_NIGHTLY_MARK), exist_ok=True)
    with open(_NIGHTLY_MARK, "w", encoding="utf-8") as f:
        f.write(today)
    if spawn is None:
        import subprocess

        def spawn():
            log = open(os.path.join(ROOT, "logs", "security", f"nightly_{today}.out"), "w",
                       encoding="utf-8", errors="replace")
            subprocess.Popen([sys.executable, "-m", "tools.security_nightly"], cwd=ROOT,
                             stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    spawn()
    print(f"🛡️ security nightly started ({today})", flush=True)
    return True


def run_security_nightly_now(now=None) -> int:
    """The nightly in the FOREGROUND for a scheduler's own job (Olympus-Security-Nightly): marks
    the day exactly like maybe_start_security_nightly, so a loop daemon started the same day does
    not run it a second time, then waits for it and returns its exit code."""
    import subprocess
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    os.makedirs(os.path.dirname(_NIGHTLY_MARK), exist_ok=True)
    with open(_NIGHTLY_MARK, "w", encoding="utf-8") as f:
        f.write(today)
    print(f"🛡️ security nightly ({today})", flush=True)
    return subprocess.run([sys.executable, "-m", "tools.security_nightly"], cwd=ROOT,
                          stdin=subprocess.DEVNULL,
                          env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")).returncode


def main(once: bool = False, scheduled: bool = False) -> int:
    from core.daemon_lock import acquire, holder, release
    once = once or scheduled
    if not acquire("kb_sync"):
        print(f"⛔ kb sync daemon already running (pid {holder('kb_sync')})", flush=True)
        return 1
    code = 0
    try:
        print(f"🔄 KB sync daemon — every {INTERVAL_S}s, lookback {LOOKBACK_H}h, "
              f"probe every {PROBE_EVERY_N} rounds (state: {STATE_PATH})", flush=True)
        rounds = 0
        while True:
            t0 = time.time()
            try:
                # probe ถี่กว่านี้ไม่ได้ข้อมูลเพิ่ม — คุณภาพการค้นขยับตามข้อมูลที่ ingest เข้ามา
                # ไม่ได้ขยับทุกครึ่งชั่วโมง · รอบเดียวจบ (--once) ยิงเสมอ จะได้ใช้เช็คด้วยมือได้
                do_probe = (probe_due(_previous_state(), datetime.now()) if scheduled
                            else once or (rounds % PROBE_EVERY_N == 0))
                rep = run_round(with_probe=do_probe)
                rounds += 1
                p = rep.get("probe") or {}
                mark = "✅" if rep["ok"] and rep["drift_clean"] and p.get("clean") is not False else "⚠️"
                extra = ""
                if p:
                    extra = (f" · probe {p.get('passed')}/{p.get('scored')}"
                             f"{' · ปน ' + str(p['bleed']) if p.get('bleed') else ''}"
                             if "error" not in p else f" · probe error: {p['error'][:60]}")
                lb = rep.get("lookback_h") or {}
                if any(h > LOOKBACK_H for h in lb.values()):
                    extra += " · caught up " + ", ".join(f"{s} {h}h" for s, h in lb.items())
                print(f"{mark} round done in {time.time()-t0:.0f}s — "
                      f"steps ok={rep['ok']} drift clean={rep['drift_clean']}{extra}", flush=True)
                code = verdict_code(rep)
                if scheduled and code:
                    for kind in ("steps", "drift"):
                        for k, v in rep[kind].items():
                            if not v.get("ok", v.get("clean")):
                                print(f"--- {kind}.{k} ---", flush=True)
                                print(v.get("tail", ""), flush=True)
            except Exception as e:
                print(f"❌ round failed: {e}", flush=True)
                code = 2
            if once:
                return code
            try:
                maybe_start_security_nightly()
            except Exception as e:                              # noqa: BLE001
                print(f"❌ security nightly not started: {e}", flush=True)
            time.sleep(INTERVAL_S)
    finally:
        release("kb_sync")


if __name__ == "__main__":
    if "--security-nightly" in sys.argv:
        sys.exit(run_security_nightly_now())
    sys.exit(main(once="--once" in sys.argv, scheduled="--scheduled" in sys.argv) or 0)
