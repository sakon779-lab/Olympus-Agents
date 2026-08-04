import sys
import os
import core.network_fix

# 1. Setup Path
sys.path.append(os.getcwd())

# 2. ✅ Force Identity BEFORE importing agent
from core.config import settings
settings.CURRENT_AGENT_NAME = "Themis"

# 3. Import Agent
from agents.themis.agent import run_themis_task

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python run_themis.py \"Review the design for SCRUM-37\"")
    else:
        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Themis")

        from core.agent_context import tag_run_from_task
        tag_run_from_task(sys.argv[1])
        print(run_themis_task(sys.argv[1]))
