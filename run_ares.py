"""Run a red-team round against a card's QA deployment.

    python run_ares.py ONODE-8
    python run_ares.py "Attack ONODE-8 — focus on POST /passes and the payment gateway"
"""
import os
import sys

import core.network_fix  # noqa: F401

sys.path.append(os.getcwd())

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"

from agents.ares.agent import run_ares_task  # noqa: E402

if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    arg = " ".join(sys.argv[1:])
    task = arg if " " in arg else (f"Attack {arg}: the card's endpoints first, then what they touch. "
                                   f"Record only findings that reproduce.")
    print(run_ares_task(task))
