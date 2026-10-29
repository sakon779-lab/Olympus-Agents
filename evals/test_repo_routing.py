# -*- coding: utf-8 -*-
"""Repo routing ต่อ prefix (SCRUM-37 landmine) — การ์ด payment ห้ามลง repo ที่จอดรถอีก"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["DEV_REPO_URL_SCRUM"] = "https://example.com/payment.git"
os.environ["DEV_REPO_URL_PLRS"] = "https://example.com/parking.git"

from core.agent_context import set_issue_key
from core.config import settings

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


try:
    settings.CURRENT_AGENT_NAME = "Hephaestus"
    set_issue_key("SCRUM-37")
    check("SCRUM card -> payment repo", settings.TARGET_REPO_URL.endswith("payment.git"))
    check("workspace follows the repo", settings.AGENT_WORKSPACE.endswith("payment_Hephaestus"))
    set_issue_key("PLRS-99")
    check("PLRS card -> parking repo", settings.TARGET_REPO_URL.endswith("parking.git"))
    set_issue_key("WM-1")
    check("unmapped prefix -> global default", settings.TARGET_REPO_URL == settings.DEV_REPO_URL)
    set_issue_key(None)
    check("no issue key in context -> global default (old behaviour intact)",
          settings.TARGET_REPO_URL == settings.DEV_REPO_URL)

    settings.CURRENT_AGENT_NAME = "Athena"
    set_issue_key("SCRUM-37")
    check("QA agent ignores prefix routing (qa repo)",
          settings.TARGET_REPO_URL == settings.QA_REPO_URL)
finally:
    set_issue_key(None)
    os.environ.pop("DEV_REPO_URL_SCRUM", None)
    os.environ.pop("DEV_REPO_URL_PLRS", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
