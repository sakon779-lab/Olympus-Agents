"""Run a blue-team round.

    python run_aegis.py SEC-ONODE-8-1            # triage it, design the defense, open its fix card
    python run_aegis.py ONODE-8                  # every open finding of a card
    python run_aegis.py "verify SEC-ONODE-8-1"   # the fix is deployed: replay and close if CLOSED
"""
import os
import sys

import core.network_fix  # noqa: F401

sys.path.append(os.getcwd())

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Aegis"

from agents.aegis.agent import run_aegis_task  # noqa: E402

if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    arg = " ".join(sys.argv[1:])
    if " " not in arg:
        arg = (f"Defend against {arg}: replay it, find the root cause in the code, triage it, design "
               f"the layered defense and open its fix card.")
    print(run_aegis_task(arg))
