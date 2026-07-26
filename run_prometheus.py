import sys
import os
import core.network_fix

# 1. Setup Path
sys.path.append(os.getcwd())

# 2. ✅ Force Identity BEFORE importing agent
from core.config import settings
settings.CURRENT_AGENT_NAME = "Prometheus"

# 3. Import Agent
from agents.prometheus.agent import run_prometheus_task

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python run_prometheus.py \"Design the technical contract for SCRUM-29\"")
    else:
        task = sys.argv[1]
        # tag token usage so it's attributed to the project (issue_key prefix) + this run.
        # run_fullchain.py does this for the chain; a standalone run must do it too, or the rows
        # land with NULL issue_key/run_id and drop out of the per-project dashboard.
        import re, uuid
        from core.agent_context import set_run_id, set_issue_key
        m = re.search(r"[A-Z]+-\d+", task.upper())
        if m:
            set_issue_key(m.group(0))
        set_run_id(uuid.uuid4().hex[:12])

        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Prometheus")

        run_prometheus_task(task)
