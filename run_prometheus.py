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
        # one helper, every runner — see core.agent_context.tag_run_from_task
        from core.agent_context import tag_run_from_task
        tag_run_from_task(task)

        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Prometheus")

        # --resume <job_id>: continue a HALTED job from its checkpoint (core/loop_graph.py)
        # --resume <job_id> --say "<message>": continue a FINISHED job with news (core/loop_graph.py)
        if "--resume" in sys.argv[2:]:
            say = sys.argv[sys.argv.index("--say") + 1] if "--say" in sys.argv[2:] else ""
            run_prometheus_task(task, job_id=sys.argv[sys.argv.index("--resume") + 1], resume=True, follow_up=say)
        else:
            run_prometheus_task(task)
