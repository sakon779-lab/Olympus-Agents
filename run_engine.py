"""Host-side control engine — lets the /monitor Run and Stop the chain itself (no Claude needed).

The containerized gateway is the dashboard (it can't run agents). This tiny host service is the
button-box behind the monitor: it spawns and kills the chain worker (run_fullchain.py) — exactly
the manual "launch / kill process" steps, turned into HTTP the monitor can call.

    POST /run   {issue_key}  -> start the chain for a ticket (spawn run_fullchain.py)
    POST /stop               -> kill the running chain (whole process tree)
    GET  /status             -> {running, issue_key, pid}

The chain writes events to the shared Redis, so http://localhost:8100/monitor shows it live.

Start once on the host, then drive everything from the monitor:
    python run_engine.py
"""
import sys
import os
import re
import subprocess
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
PY = sys.executable
STATE = {"proc": None, "issue_key": None}

app = FastAPI(title="Olympus Engine")
# the monitor is served from :8100 (or file://) — allow it to call this control API
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def _alive() -> bool:
    p = STATE["proc"]
    return p is not None and p.poll() is None


@app.post("/run")
async def run(request: Request):
    body = await request.json()
    key = str(body.get("issue_key", "")).strip().upper()
    if not re.fullmatch(r"[A-Z]+-\d+", key):
        return JSONResponse({"ok": False, "error": "issue_key must look like SCRUM-37"}, status_code=400)
    if _alive():
        return JSONResponse({"ok": False, "error": "a run is already active",
                             "issue_key": STATE["issue_key"]}, status_code=409)

    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    logf = open(os.path.join(ROOT, "logs", "fullchain.log"), "w", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=ROOT,
               REDIS_URL=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    STATE["proc"] = subprocess.Popen(
        [PY, os.path.join(ROOT, "run_fullchain.py"), key],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    STATE["issue_key"] = key
    print(f"▶️  run {key} (pid {STATE['proc'].pid})", flush=True)
    return {"ok": True, "running": True, "issue_key": key, "pid": STATE["proc"].pid}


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
    STATE["proc"], STATE["issue_key"] = None, None
    print(f"⏹️  stopped {key}", flush=True)
    return {"ok": True, "running": False, "stopped": key}


@app.get("/status")
def status():
    return {"running": _alive(),
            "issue_key": STATE["issue_key"] if _alive() else None,
            "pid": STATE["proc"].pid if _alive() else None}


if __name__ == "__main__":
    import uvicorn
    print("🎛️  Olympus Engine on http://localhost:8090", flush=True)
    print("    POST /run {issue_key} · POST /stop · GET /status — driven by the monitor", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")
