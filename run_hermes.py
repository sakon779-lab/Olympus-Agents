import sys
import os
import core.network_fix

sys.path.append(os.getcwd())

from core.config import settings
settings.CURRENT_AGENT_NAME = "Hermes"

from agents.hermes.agent import run_hermes_task

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python run_hermes.py \"Deploy SCRUM-29 to QA\"")
    else:
        run_hermes_task(sys.argv[1])
