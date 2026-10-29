"""Host-side control engine — lets the /monitor Run and Stop the chain itself (no Claude needed).

The containerized gateway is the dashboard (it can't run agents). This tiny host service is the
button-box behind the monitor: it spawns and kills the chain worker (run_fullchain.py) — exactly
the manual "launch / kill process" steps, turned into HTTP the monitor can call.

    POST /run   {issue_key, entry?}  -> start the chain (spawn run_fullchain.py); entry = where to
                                        begin (default full run from Prometheus)
    POST /stop               -> kill the running chain (whole process tree)
    POST /sync  {issue_key}  -> Apollo-sync a ticket into the KB (Jira -> Neo4j + vector + SQL)
    GET  /status             -> {running, issue_key, entry, pid, sync:{...}}
    GET  /entries            -> the valid entry points + labels (feeds the monitor's dropdown)

The chain writes events to the shared Redis, so http://localhost:8100/monitor shows it live.

Start once on the host, then drive everything from the monitor:
    python run_engine.py
"""
import sys
import os
import re
from core.ticket_key import TICKET_KEY
import subprocess
import threading
import core.network_fix

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.append(os.getcwd())

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)  # so the /sync worker can import core/tools even if cwd differs
PY = sys.executable
STATE = {"proc": None, "issue_key": None, "entry": None}
# Apollo sync runs IN-PROCESS on a daemon thread (it's a Python function, not a worker script);
# the heavy Olympus imports are lazy (inside the thread) so the engine stays quick to start.
SYNC = {"thread": None, "issue_key": None, "status": "idle", "detail": ""}

# Where the chain can be entered — the event that kicks off each stage, with a human label for
# the monitor dropdown. run_fullchain.py owns the authoritative ENTRY_POINTS set and re-validates
# (exits 2 on an unknown entry), so this is the friendly front door, not the last line of defence.
ENTRIES = [
    ("design.requested", "Full chain — Prometheus → Themis → Athena + Hephaestus → …"),
    ("design.approved", "Resume: Athena + Hephaestus (contract already approved)"),
    ("testcsv.ready", "Re-run Themis gate 2 (against existing test CSV)"),
    ("code.ready", "Re-review the open branch at gate 3 (no rework)"),
    ("code.merged", "Skip to Hermes (deploy QA)"),
    ("deploy.done", "Skip to Artemis (run tests)"),
]
VALID_ENTRIES = {e for e, _ in ENTRIES}
DEFAULT_ENTRY = "design.requested"

app = FastAPI(title="Olympus Engine")
# the monitor is served from :8100 (or file://) — allow it to call this control API
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def _alive() -> bool:
    p = STATE["proc"]
    return p is not None and p.poll() is None


def _sync_alive() -> bool:
    t = SYNC["thread"]
    return t is not None and t.is_alive()


def _run_sync(key: str):
    """Apollo-sync one ticket into the KB (Jira -> Neo4j + vector + SQL). Heavy imports are lazy."""
    try:
        from core.config import settings
        settings.CURRENT_AGENT_NAME = "Apollo"
        from tools.sync_jira_pipeline import sync_ticket_to_knowledge_base
        res = sync_ticket_to_knowledge_base(key)
        SYNC["status"], SYNC["detail"] = "done", str(res)[:200]
        print(f"📥 synced {key}: {SYNC['detail']}", flush=True)
    except Exception as e:  # noqa: BLE001 — report any failure back to the monitor, don't crash the engine
        SYNC["status"], SYNC["detail"] = "error", f"{type(e).__name__}: {e}"
        print(f"❌ sync {key} failed: {SYNC['detail']}", flush=True)


@app.post("/run")
async def run(request: Request):
    body = await request.json()
    key = str(body.get("issue_key", "")).strip().upper()
    entry = str(body.get("entry") or DEFAULT_ENTRY).strip()
    if not re.fullmatch(TICKET_KEY, key):
        return JSONResponse({"ok": False, "error": "issue_key must look like SCRUM-37"}, status_code=400)
    if entry not in VALID_ENTRIES:
        return JSONResponse({"ok": False, "error": f"unknown entry '{entry}'",
                             "valid": sorted(VALID_ENTRIES)}, status_code=400)
    if _alive():
        return JSONResponse({"ok": False, "error": "a run is already active",
                             "issue_key": STATE["issue_key"]}, status_code=409)

    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    logf = open(os.path.join(ROOT, "logs", "fullchain.log"), "w", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=ROOT,
               REDIS_URL=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    STATE["proc"] = subprocess.Popen(
        [PY, os.path.join(ROOT, "run_fullchain.py"), key, entry],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    STATE["issue_key"], STATE["entry"] = key, entry
    print(f"▶️  run {key} | entry={entry} (pid {STATE['proc'].pid})", flush=True)
    return {"ok": True, "running": True, "issue_key": key, "entry": entry, "pid": STATE["proc"].pid}


@app.post("/stop")
def stop():
    if not _alive():
        return {"ok": True, "running": False, "note": "nothing running"}
    p = STATE["proc"]
    try:  # kill the whole tree so daemon-thread agents die with it (Windows)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    except Exception:
        p.kill()
    key = STATE["issue_key"]
    STATE["proc"], STATE["issue_key"], STATE["entry"] = None, None, None
    print(f"⏹️  stopped {key}", flush=True)
    return {"ok": True, "running": False, "stopped": key}


# ── host daemons (merge watcher / kb sync) — ปุ่มบน monitor แทนการเปิด terminal เอง ──────────
# singleton บังคับที่ตัว daemon เอง (core.daemon_lock): ใครกดซ้ำ/เปิดมือซ้อน process ใหม่พิมพ์
# เหตุผลแล้วจบตัวเองทันที — engine แค่ spawn/kill ตาม pid ใน lock file จึงคุมได้แม้ตัวที่รันอยู่
# ไม่ได้ถูก start จากปุ่มนี้
DAEMONS = {"merge_watcher": "run_merge_watcher.py", "kb_sync": "run_kb_sync.py"}


def _daemon_state() -> dict:
    from core.daemon_lock import holder
    return {name: {"running": (pid := holder(name)) is not None, "pid": pid}
            for name in DAEMONS}


@app.get("/daemons")
def daemons():
    return _daemon_state()


@app.post("/daemons/{name}/start")
def daemon_start(name: str):
    if name not in DAEMONS:
        return JSONResponse({"error": f"unknown daemon '{name}'"}, status_code=404)
    from core.daemon_lock import holder
    pid = holder(name)
    if pid is not None:
        return {"ok": True, "already_running": True, "pid": pid}
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    log = open(os.path.join(ROOT, "logs", f"{name}.out"), "a", encoding="utf-8")
    p = subprocess.Popen([PY, os.path.join(ROOT, DAEMONS[name])], cwd=ROOT,
                         stdout=log, stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    print(f"▶ started {name} (pid {p.pid})", flush=True)
    return {"ok": True, "started": name, "pid": p.pid}


@app.post("/daemons/{name}/stop")
def daemon_stop(name: str):
    if name not in DAEMONS:
        return JSONResponse({"error": f"unknown daemon '{name}'"}, status_code=404)
    from core.daemon_lock import holder
    pid = holder(name)
    if pid is None:
        return {"ok": True, "running": False, "note": "not running"}
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    print(f"⏹️  stopped {name} (pid {pid})", flush=True)
    return {"ok": True, "stopped": name, "pid": pid}


# ── KB retrieval probe: กดวัดเดี๋ยวนี้ (SCRUM-65) ────────────────────────────────────────────
# probe ไม่กิน token เลย — embedding เป็น Ollama ในเครื่อง, reranker เป็น CrossEncoder ในเครื่อง,
# ask_apollo ไม่เรียก LLM สักครั้ง (วัดจริง 26 ส.ค.: หน้าต่างที่ probe ยิง 18 คำถาม = 0 call)
# ที่กินคือ GPU ไม่กี่วินาที ปุ่มนี้จึงมีไว้เพื่อ "อยากรู้เดี๋ยวนี้" ไม่ใช่เพื่อประหยัดเงิน
# ต้องรันฝั่ง host: gateway อยู่ใน Docker ซึ่งไม่มีทั้ง Ollama และ torch
_probe_lock = threading.Lock()


@app.post("/kb/probe")
def kb_probe():
    if not _probe_lock.acquire(blocking=False):
        return JSONResponse({"error": "probe กำลังรันอยู่แล้ว"}, status_code=409)
    try:
        import json as _json

        from run_kb_sync import STATE_PATH, run_probe
        result = run_probe()
        # เขียนกลับลง state file เดิม เพื่อให้ chip บน monitor อ่านที่เดียวกับรอบอัตโนมัติ
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                st = _json.load(f)
        except Exception:
            st = {}
        st["probe"] = result
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            _json.dump(st, f, ensure_ascii=False, indent=1)
        print(f"🔎 probe: {result['passed']}/{result['scored']} · ปน {result['bleed']}", flush=True)
        return {"ok": True, **result}
    except Exception as e:                                    # noqa: BLE001
        return JSONResponse({"error": str(e)[:300]}, status_code=500)
    finally:
        _probe_lock.release()


# ── gate-3 mode switch (monitor chip) ────────────────────────────────────────────────────────
# โหมดนี้เป็นสวิตช์ที่ผลแรงที่สุดบนหน้า monitor (auto = Themis กด merge เอง) แต่เดิมเปลี่ยนได้
# ทางเดียวคือเปิด .env แก้มือ — ทั้งที่ทุกปุ่มอื่นบนหน้านั้นสั่งได้หมดแล้ว
GATE3_MODES = ("off", "advisory", "blocking", "auto")


def set_gate3_mode_text(env_text: str, mode: str) -> str:
    """คืนเนื้อ .env ที่ THEMIS_GATE3_MODE ถูกตั้งเป็น `mode` — แก้บรรทัดเดิมในที่ ไม่แตะบรรทัดอื่น
    (ถ้าไม่มีบรรทัดนั้นเลยก็ต่อท้ายให้) แยกเป็นฟังก์ชันบริสุทธิ์เพื่อ eval ได้โดยไม่แตะไฟล์จริง"""
    lines = env_text.splitlines()
    out, found = [], False
    for line in lines:
        if line.strip().startswith("THEMIS_GATE3_MODE=") and not line.strip().startswith("#"):
            out.append(f"THEMIS_GATE3_MODE={mode}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"THEMIS_GATE3_MODE={mode}")
    return "\n".join(out) + ("\n" if env_text.endswith("\n") else "")


@app.post("/config/gate3")
async def set_gate3(request: Request):
    body = await request.json()
    mode = str(body.get("mode", "")).strip().lower()
    if mode not in GATE3_MODES:
        return JSONResponse({"ok": False, "error": f"mode must be one of {list(GATE3_MODES)}"},
                            status_code=400)
    from core.config import ENV_FILE
    env_path = ENV_FILE   # เส้นนี้ **เขียน** .env — เขียนผิดไฟล์คือสลับโหมดลม
    try:
        with open(env_path, encoding="utf-8") as f:
            text = f.read()
        with open(env_path, "w", encoding="utf-8", newline="") as f:
            f.write(set_gate3_mode_text(text, mode))
    except OSError as e:
        return JSONResponse({"ok": False, "error": f"cannot write .env: {e}"}, status_code=500)
    print(f"⚙️  gate3 mode -> {mode}", flush=True)
    # การรันครั้งถัดไปอ่านค่าใหม่เอง (chain เกิดเป็น process ใหม่ทุกครั้ง); ที่กำลังวิ่งอยู่ใช้ค่าเดิม
    return {"ok": True, "mode": mode,
            "note": "applies to the next chain run; a run in flight keeps the old mode"}


@app.post("/sync")
async def sync(request: Request):
    body = await request.json()
    key = str(body.get("issue_key", "")).strip().upper()
    if not re.fullmatch(TICKET_KEY, key):
        return JSONResponse({"ok": False, "error": "issue_key must look like PLRS-8"}, status_code=400)
    if _sync_alive():
        return JSONResponse({"ok": False, "error": "a sync is already running",
                             "issue_key": SYNC["issue_key"]}, status_code=409)
    SYNC.update(issue_key=key, status="running", detail="")
    SYNC["thread"] = threading.Thread(target=_run_sync, args=(key,), daemon=True)
    SYNC["thread"].start()
    print(f"📥 sync {key} started", flush=True)
    return {"ok": True, "syncing": True, "issue_key": key}


@app.get("/status")
def status():
    return {"running": _alive(),
            "issue_key": STATE["issue_key"] if _alive() else None,
            "entry": STATE["entry"] if _alive() else None,
            "pid": STATE["proc"].pid if _alive() else None,
            "sync": {"running": _sync_alive(),
                     "issue_key": SYNC["issue_key"],
                     "status": "running" if _sync_alive() else SYNC["status"],
                     "detail": SYNC["detail"]}}


@app.get("/entries")
def entries():
    """The valid entry points (value + label) so the monitor builds its dropdown from one source."""
    return {"default": DEFAULT_ENTRY,
            "entries": [{"value": e, "label": lbl} for e, lbl in ENTRIES]}


if __name__ == "__main__":
    import uvicorn
    print("🎛️  Olympus Engine on http://localhost:8090", flush=True)
    print("    POST /run {issue_key, entry?} · POST /stop · POST /sync {issue_key} · GET /status · GET /entries", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")
