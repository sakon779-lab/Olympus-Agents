"""Hermes — the Deploy agent (messenger / delivery).

Unlike the reasoning agents, Hermes is a DETERMINISTIC pipeline (no LLM): on demand
it deploys the merged main of the dev repo to an isolated QA environment and signals
Artemis. This decouples "what is deployed" from Hephaestus's live dev workspace.

Pipeline: sync workspace to origin/main -> bring up the QA docker stack (payment_qa,
:8001) -> health-check -> record a deploy signal in Apollo's KB for Artemis's gate.
"""
import os
import re
import sys
import time
import subprocess
import logging
from datetime import datetime
import core.network_fix
from core.network_fix import make_session

try:
    sys.stdout.reconfigure(encoding='utf-8')  # DualLogger writes to a cp1252 console otherwise
except Exception:
    pass

from core.config import settings
from core.utils import DualLogger

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Hermes] %(message)s')
logger = logging.getLogger("Hermes")

QA_PROJECT = "payment_qa"
QA_COMPOSE = "docker-compose.qa.yml"
QA_URL = "http://localhost:8001"
QA_HEALTH_PATH = "/openapi.json"  # FastAPI serves this → 200 when the app is up


def _sync_to_main(issue_key: str) -> tuple:
    """Clone/refresh Hermes's deploy workspace to merged origin/main.
    A deploy workspace is disposable (unlike a dev workspace) → hard reset is correct."""
    from core.tools.git_ops import git_setup_workspace, run_git_cmd
    ws = settings.AGENT_WORKSPACE  # payment_Hermes (Hermes is a dev-repo agent)
    # reuse robust clone + token auth; it may leave us on a feature branch — we force main next
    git_setup_workspace(issue_key, agent_name="Hermes")
    run_git_cmd("git fetch origin main", cwd=ws)
    run_git_cmd("git checkout -B main origin/main", cwd=ws)
    run_git_cmd("git reset --hard origin/main", cwd=ws)
    sha = run_git_cmd("git rev-parse --short HEAD", cwd=ws).strip()
    return ws, sha


def _deploy_qa(workspace: str) -> tuple:
    """Bring up the isolated QA stack from the workspace. Returns (ok, log_tail)."""
    compose_path = os.path.join(workspace, QA_COMPOSE)
    if not os.path.exists(compose_path):
        return False, f"{QA_COMPOSE} not found in workspace (is it merged to main?)"
    cmd = ["docker", "compose", "-p", QA_PROJECT, "-f", QA_COMPOSE, "up", "-d", "--build"]
    logger.info(f"🚢 Deploying QA stack: {' '.join(cmd)} (cwd={workspace})")
    try:
        res = subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return False, "docker compose up timed out after 600s"
    out = (res.stdout or "") + (res.stderr or "")
    return res.returncode == 0, out[-800:]


def _healthcheck(timeout_s: int = 150) -> bool:
    """Poll the QA API until it answers 200 (or timeout)."""
    session = make_session()  # plain — localhost, no spoofing
    deadline = time.time() + timeout_s
    url = QA_URL + QA_HEALTH_PATH
    while time.time() < deadline:
        try:
            r = session.get(url, timeout=5)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def run_hermes_deploy(issue_key: str, job_id: str = None) -> str:
    """Deploy merged main to the QA env and signal Artemis. Deterministic — no LLM."""
    log_filename = os.path.join("logs", "hermes", f"job_{job_id or issue_key}.log")
    os.makedirs(os.path.dirname(log_filename), exist_ok=True)
    original_stdout = sys.stdout
    sys.stdout = DualLogger(log_filename)
    try:
        print("=" * 50)
        print("🪽 Launching Hermes (Deploy)...")
        print(f"📅 Time: {datetime.now()} | Ticket: {issue_key}")
        print("=" * 50)

        # 1. sync
        try:
            ws, sha = _sync_to_main(issue_key)
            print(f"✅ Synced workspace to origin/main @ {sha}")
        except Exception as e:
            logger.exception("sync failed")
            return f"❌ Deploy FAILED at sync: {e}"

        # 2. deploy
        ok, log_tail = _deploy_qa(ws)
        if not ok:
            return f"❌ Deploy FAILED bringing up QA stack:\n{log_tail}"
        print("✅ QA stack up (payment_qa)")

        # 3. healthcheck
        if not _healthcheck():
            return f"❌ Deploy up but health-check FAILED — {QA_URL}{QA_HEALTH_PATH} never returned 200."
        print(f"✅ Health-check OK: {QA_URL}")

        # 4. signal Artemis (via Apollo KB)
        from core.tools.apollo_client import record_deploy_signal
        sig = record_deploy_signal(issue_key, QA_URL, status="deployed")
        print(f"📡 {sig}")

        return (f"✅ DEPLOYED {issue_key} to QA env @ {QA_URL} (main @ {sha}).\n"
                f"   {sig}\n"
                f"   Artemis can now run against {QA_URL} (gate: deploy signal + test CSV).")
    finally:
        if 'original_stdout' in locals():
            sys.stdout = original_stdout


def run_hermes_task(task: str, job_id: str = None) -> str:
    """Entry point matching the agent runner/MCP pattern. Extracts the ticket key."""
    m = re.search(r"[A-Z]+-\d+", task or "")
    if not m:
        return "❌ No Jira ticket key found in the task (e.g. 'Deploy SCRUM-29 to QA')."
    return run_hermes_deploy(m.group(0), job_id=job_id)
