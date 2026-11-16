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
    out = run_ares_task(task)
    print(out)
    # 0 = the round was an attack; 3 = it was not (stalled, halted, refused, too few probes) — the
    # chain reads the round's record, this is for a person or a job running the script directly
    sys.exit(3 if out is None or "NOT A CLEAN RESULT" in str(out) or str(out).startswith("⛔") else 0)
