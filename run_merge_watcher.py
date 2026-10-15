# -*- coding: utf-8 -*-
"""Merge watcher — ปิดวงสุดท้ายของ pipeline (SCRUM-59): PR ที่ถูก merge ต้องถูก deploy เสมอ
ไม่ว่าใครเป็นคนกด merge และไม่ว่าตอนนั้นจะมี engine รันอยู่หรือไม่.

ทำไมต้องมี: chain ปกติจบที่ PR (human circuit breaker) — คน merge บน GitHub แล้ว "ไม่มีอะไร
เกิดขึ้น" จนกว่าจะมีคนมารัน entry code.merged เอง. webhook ของ gateway (/webhooks/github) ก็
รับได้แต่ (1) ต้องมี tunnel URL ที่นิ่ง ซึ่ง quick tunnel เปลี่ยนทุกรีสตาร์ท (2) gateway ใน
Docker ปิด choreography โดยตั้งใจ — event ถูกบันทึกแต่ไม่มีใคร deploy. ตัวนี้จึง poll ฝั่ง host:

    ทุก MERGE_WATCH_INTERVAL_S วินาที → GitHub API ดู PR ที่เพิ่ง merge บน dev repo
      → มี ticket key + ยังไม่เคยเห็น + QA ยังไม่มีโค้ดนี้ (deploy_gate_status)
      → เข้า chain ที่ code.merged (Hermes deploy → deploy.done → Artemis สอง gate) ทีละใบ

กัน deploy ซ้ำ: การ์ดที่ gate 3 (auto) merge+deploy ไปแล้วในตัว engine จะผ่าน deploy_gate_status
(deploy ใหม่กว่า merge) → watcher แค่จดว่าเห็นแล้ว. state เก็บใน logs/merge_watcher_state.json
(seen PRs + watermark) — restart แล้วไม่ replay ประวัติเก่า.

ไม่กิน LLM token ระหว่างรอ — จ่ายเฉพาะตอน chain วิ่งจริง (ซึ่งคืองานที่ต้องเกิดอยู่แล้ว).

    python run_merge_watcher.py            # เฝ้าไปเรื่อยๆ
    python run_merge_watcher.py --once     # ตรวจรอบเดียวแล้วจบ (ใช้กับ scheduler ภายนอกได้)
"""
import json
import os
import re
from core.ticket_key import TICKET_KEY
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import core.network_fix  # noqa: F401
from core.config import settings

settings.CURRENT_AGENT_NAME = "Hermes"  # ตัวแรกที่ chain นี้ปลุกคือ deploy

os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ["A2A_CHOREOGRAPHY"] = "on"

_KEY_RE = re.compile(TICKET_KEY)
STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "logs", "merge_watcher_state.json")
INTERVAL_S = int(os.getenv("MERGE_WATCH_INTERVAL_S", "120"))


def _repo_slug() -> str:
    """'owner/repo' จาก DEV_REPO_URL (ตัด token/.git ออก)"""
    url = settings.DEV_REPO_URL.split("@")[-1]
    m = re.search(r"github\.com[:/]+(.+?)(?:\.git)?$", url)
    if not m:
        raise SystemExit(f"cannot parse repo from DEV_REPO_URL: {url}")
    return m.group(1)


def _load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        # เริ่มครั้งแรก: watermark = ตอนนี้ — ไม่ replay merge เก่าทั้งประวัติ
        return {"seen": {}, "watermark": datetime.now(timezone.utc).isoformat()}


def _save_state(state: dict):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def _fetch_merged_prs(slug: str) -> list:
    """PR closed ล่าสุดจาก GitHub → เฉพาะที่ merged จริง (ผ่าน requests + GITHUB_TOKEN)"""
    import requests
    r = requests.get(
        f"https://api.github.com/repos/{slug}/pulls",
        params={"state": "closed", "sort": "updated", "direction": "desc", "per_page": 20},
        headers={"Authorization": f"Bearer {os.getenv('GITHUB_TOKEN', settings.GITHUB_TOKEN)}",
                 "Accept": "application/vnd.github+json"},
        timeout=30)
    r.raise_for_status()
    return [pr for pr in r.json() if pr.get("merged_at")]


def _extract_key(pr: dict) -> str:
    """ticket key จาก title/branch/body — regex เดียวกับ webhook ของ gateway"""
    text = f"{pr.get('title', '')} {(pr.get('head') or {}).get('ref', '')} {pr.get('body') or ''}"
    m = _KEY_RE.search(text)
    return m.group(0) if m else None


def _decide(prs: list, state: dict, gate_fn) -> list:
    """เลือกว่า PR ไหนต้องเข้า chain — pure function เพื่อ eval ได้โดยไม่แตะ network.

    คืน [(pr_number, issue_key, reason)] เฉพาะที่ต้อง deploy; PR ที่ตัดสินแล้ว (ทางไหนก็ตาม)
    ถูกจดลง state["seen"] โดย caller เพื่อไม่ตัดสินซ้ำ. gate_fn(key) -> (ok, detail):
    ok=True แปลว่า QA มีโค้ดนี้แล้ว (เช่น gate 3 auto deploy ไปแล้ว) → ข้าม."""
    watermark = datetime.fromisoformat(state["watermark"])
    actions = []
    for pr in prs:
        num = str(pr["number"])
        if num in state["seen"]:
            continue
        merged_at = datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00"))
        if merged_at <= watermark:
            state["seen"][num] = pr["merged_at"]
            continue
        key = _extract_key(pr)
        if not key:
            state["seen"][num] = pr["merged_at"]
            print(f"   ⤷ PR #{num} merged but carries no ticket key — ignored")
            continue
        ok, detail = gate_fn(key)
        state["seen"][num] = pr["merged_at"]
        if ok:
            print(f"   ⤷ PR #{num} ({key}) already live on QA — {detail[:110]}")
            continue
        actions.append((num, key, detail))
    return actions


def _run_chain(key: str):
    """เข้า chain ที่ code.merged แล้วรอจน quiesce (แบบเดียวกับ run_fullchain)"""
    from a2a.bus import BUS, make_event
    from core.agent_context import set_run_id, set_issue_key
    run_id = uuid.uuid4().hex[:12]
    set_run_id(run_id)
    set_issue_key(key)
    base_threads = threading.active_count()
    print(f"🚀 deploy chain: {key} | run_id = {run_id}", flush=True)
    BUS.emit(make_event("code.merged", {"issue_key": key, "run_id": run_id}))
    quiet = 0
    while True:
        time.sleep(10)
        active = threading.active_count() - base_threads
        quiet = quiet + 1 if active <= 0 else 0
        if quiet >= 6:
            print(f"⏸️  chain quiesced for {key}", flush=True)
            return


def main(once: bool = False):
    from core.daemon_lock import acquire, holder, release
    if not acquire("merge_watcher"):
        print(f"⛔ merge watcher already running (pid {holder('merge_watcher')}) — "
              f"สองตัวซ้อนอ่าน state แข่งกัน อาจ deploy ซ้ำ", flush=True)
        return
    try:
        slug = _repo_slug()
        from a2a.bus import BUS
        from a2a.choreography import register_all
        from core.tools.apollo_client import deploy_gate_status
        register_all(BUS)
        print(f"👁️ merge watcher on {slug} — every {INTERVAL_S}s "
              f"(state: {STATE_PATH})", flush=True)
        while True:
            state = _load_state()
            try:
                prs = _fetch_merged_prs(slug)
                actions = _decide(prs, state, deploy_gate_status)
            except Exception as e:
                print(f"⚠️ poll failed ({e}) — retrying next round", flush=True)
                actions = []
            _save_state(state)
            for num, key, detail in actions:
                print(f"🔀 PR #{num} merged → {key} needs QA: {detail[:110]}", flush=True)
                _run_chain(key)
            if once:
                return
            time.sleep(INTERVAL_S)
    finally:
        release("merge_watcher")


if __name__ == "__main__":
    main(once="--once" in sys.argv)
