import sys
import os
import core.network_fix
# 1. Setup Path
sys.path.append(os.getcwd())

# 2. ✅ SET IDENTITY (สำคัญมาก!)
from core.config import settings
settings.CURRENT_AGENT_NAME = "Artemis"

# 3. Import Agent Logic
# (สมมติว่าคุณมีไฟล์ agents/artemis/agent.py แล้ว)
try:
    from agents.artemis.agent import run_artemis_task
except ImportError:
    # เผื่อยังไม่ได้สร้างไฟล์ Artemis
    def run_artemis_task(task): print("⚠️ Artemis agent file not found yet.")

if __name__ == "__main__":
    print(f"🆔 Agent Identity: {settings.CURRENT_AGENT_NAME}")
    print(f"📂 Target Workspace: {settings.AGENT_WORKSPACE}")
    print("-" * 50)

    if len(sys.argv) < 2:
        print("Usage: python run_artemis.py \"Test SCRUM-26\"")
    else:
        task = sys.argv[1]
        # tag token usage → project (issue_key prefix) + this run, same as run_athena/run_prometheus;
        # otherwise a standalone Artemis run's rows land with NULL issue_key and drop out of the dashboard.
        import re, uuid
        from core.agent_context import set_run_id, set_issue_key
        m = re.search(r"[A-Z]+-\d+", task.upper())
        if m:
            set_issue_key(m.group(0))
        set_run_id(uuid.uuid4().hex[:12])

        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Artemis")

        run_artemis_task(task)