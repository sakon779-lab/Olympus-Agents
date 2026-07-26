import sys
import os
import core.network_fix

# 1. Setup Path ให้ Python มองเห็น folder 'core' และ 'agents'
sys.path.append(os.getcwd())

# 2. ✅ SET IDENTITY (สำคัญมาก!)
# ต้องทำก่อน Import Agent เพื่อให้ค่า Config ถูกต้องตั้งแต่เริ่ม
from core.config import settings
settings.CURRENT_AGENT_NAME = "Hephaestus"

# 3. Import Agent Logic
from agents.hephaestus.agent import run_hephaestus_task

if __name__ == "__main__":
    print(f"🆔 Agent Identity: {settings.CURRENT_AGENT_NAME}")
    print(f"📂 Target Workspace: {settings.AGENT_WORKSPACE}")
    print("-" * 50)

    if len(sys.argv) < 2:
        print("Usage: python run_hephaestus.py \"Implement SCRUM-26\"")
    else:
        task = sys.argv[1]
        # tag token usage → project (issue_key prefix) + this run, same as run_fullchain.py does;
        # otherwise a standalone run's rows land with NULL issue_key and drop out of the dashboard.
        import re, uuid
        from core.agent_context import set_run_id, set_issue_key
        m = re.search(r"[A-Z]+-\d+", task.upper())
        if m:
            set_issue_key(m.group(0))
        set_run_id(uuid.uuid4().hex[:12])

        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Hephaestus")

        run_hephaestus_task(task)