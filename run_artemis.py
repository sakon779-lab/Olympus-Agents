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
    # console ที่ไม่ใช่ utf-8 (cp1252) เขียน emoji/ไทยไม่ได้ แล้ว print() จะฆ่าคำสั่งทั้งก้อน
    from core.utils import force_utf8_output
    force_utf8_output()

    print(f"🆔 Agent Identity: {settings.CURRENT_AGENT_NAME}")
    print(f"📂 Target Workspace: {settings.AGENT_WORKSPACE}")
    print("-" * 50)

    if len(sys.argv) < 2:
        print("Usage: python run_artemis.py \"Test SCRUM-26\"")
    else:
        task = sys.argv[1]
        # one helper, every runner — see core.agent_context.tag_run_from_task
        from core.agent_context import tag_run_from_task
        tag_run_from_task(task)

        # โหลด model ขึ้น VRAM ก่อน — pod ใหม่ cold start เกิน timeout ของ query_qwen
        from core.llm_client import warmup_ollama
        warmup_ollama(agent_name="Artemis")

        # --resume <job_id>: continue a HALTED job from its checkpoint (core/loop_graph.py)
        # --resume <job_id> --say "<message>": continue a FINISHED job with news (core/loop_graph.py)
        if "--resume" in sys.argv[2:]:
            say = sys.argv[sys.argv.index("--say") + 1] if "--say" in sys.argv[2:] else ""
            run_artemis_task(task, job_id=sys.argv[sys.argv.index("--resume") + 1], resume=True, follow_up=say)
        else:
            run_artemis_task(task)