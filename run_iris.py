"""Run Iris — the UX/UI designer — on one card.

    python run_iris.py ONODE-14                 # write the ui section + mockup on the card's branch
    python run_iris.py ONODE-14 --resume <job>  # continue a halted round
"""
import os
import sys

import core.network_fix  # noqa: F401

sys.path.append(os.getcwd())

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Iris"

from agents.iris.agent import run_iris_task  # noqa: E402

if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    args = [a for a in sys.argv[1:]]
    if not args:
        print(__doc__)
        sys.exit(2)
    resume = None
    if "--resume" in args:
        i = args.index("--resume")
        resume = args[i + 1]
        del args[i:i + 2]
    print(run_iris_task(" ".join(args), job_id=resume, resume=bool(resume)))
