import sys
import os
import core.network_fix

# 1. Setup Path
sys.path.append(os.getcwd())

# 2. ✅ SET IDENTITY (สำคัญมาก!)
from core.config import settings
settings.CURRENT_AGENT_NAME = "Apollo"

# 3. Import Agent Logic
try:
    from agents.apollo.agent import run_apollo_task
except ImportError as e:
    # เผื่อไฟล์ Agent มีปัญหา หรือยังไม่สร้าง
    print(f"⚠️ Error importing Apollo agent: {e}")
    def run_apollo_task(task): print("❌ Apollo agent file not found or has errors.")

if __name__ == "__main__":
    # console ที่ไม่ใช่ utf-8 (cp1252) เขียน emoji/ไทยไม่ได้ แล้ว print() จะฆ่าคำสั่งทั้งก้อน
    from core.utils import force_utf8_output
    force_utf8_output()

    print(f"🏛️ Agent Identity: {settings.CURRENT_AGENT_NAME}")
    print(f"📂 Target Workspace: {settings.AGENT_WORKSPACE}")
    print("-" * 50)

    if len(sys.argv) < 2:
        print("Usage: python run_apollo.py \"Sync SCRUM-26\"")
    else:
        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Apollo")

        task = sys.argv[1]
        from core.agent_context import tag_run_from_task
        tag_run_from_task(task)
        # --resume <job_id>: continue a HALTED job from its checkpoint (core/loop_graph.py)
        # --resume <job_id> --say "<message>": continue a FINISHED job with news (core/loop_graph.py)
        if "--resume" in sys.argv[2:]:
            say = sys.argv[sys.argv.index("--say") + 1] if "--say" in sys.argv[2:] else ""
            run_apollo_task(task, job_id=sys.argv[sys.argv.index("--resume") + 1], resume=True, follow_up=say)
        else:
            run_apollo_task(task)