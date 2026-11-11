# -*- coding: utf-8 -*-
"""Athena prompt-regression eval.

Runs the REAL Athena agent loop (real LLM via Ollama/RunPod) against fixture
Jira tickets, with Jira/git tools stubbed out, then asserts properties of the
generated CSV. Use this after ANY change to the Athena system prompt or skill
files to catch regressions before touching a real ticket.

Usage:
    python evals/run_athena_eval.py                     # all fixtures
    python evals/run_athena_eval.py SCRUM-DEMO-1        # one fixture
"""
import sys
import os
import json
import glob
from datetime import datetime

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Athena"

import agents.athena.agent as athena  # noqa: E402
from evals.athena_checks import load_csv, check_rows  # noqa: E402

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")


class _EvalSettings:
    """Delegates everything to the real settings but redirects TEST_DESIGN_DIR."""
    def __init__(self, real, design_dir):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_design_dir", design_dir)

    def __getattr__(self, name):
        if name == "TEST_DESIGN_DIR":
            return object.__getattribute__(self, "_design_dir")
        return getattr(object.__getattribute__(self, "_real"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_real"), name, value)


def _stub_tools(fixture_md: str):
    athena.TOOLS.update({
        "get_jira_issue": lambda issue_key: f"[SUCCESS] JIRA {issue_key}:\n{fixture_md}",
        "git_setup_workspace": lambda **kw: "[SUCCESS] Workspace ready (eval stub).",
        "git_commit": lambda message: "[SUCCESS] Committed (eval stub).",
        "git_push": lambda branch_name=None: "[SUCCESS] Pushed (eval stub).",
        "git_pull": lambda branch_name=None: "[SUCCESS] Pulled (eval stub).",
        "git_refresh_auth": lambda: "[SUCCESS] Auth refreshed (eval stub).",
        "create_pr": lambda title, body=None, base_branch=None, head_branch=None:
            "[SUCCESS] PR created: http://eval.stub/pr/1",
        "list_files": lambda directory=None: "test_designs/",
        "read_file": lambda file_path: "[ERROR] File reading is disabled in eval mode.",
    })
    # Athena's save syncs the CSV into the KB as part of delivery — in an eval that is the REAL
    # graph: every run had written its fixture (SCRUM-DEMO-1, 20 TestCases) into production Neo4j
    # until 11 Nov 2026. The eval measures the CSV; the KB write is stubbed like git and Jira.
    import tools.sync_test_pipeline as stp
    stp.sync_test_pipeline = lambda issue_key, csv_file_path: {
        "success": True, "note": "eval stub — nothing written to the KB"}


def run_one(ticket: str, max_steps: int = 15) -> bool:
    fixture_path = os.path.join(FIXTURES_DIR, f"{ticket}.md")
    expected_path = os.path.join(FIXTURES_DIR, f"{ticket}.expected.json")
    with open(fixture_path, encoding="utf-8") as f:
        fixture_md = f.read()
    with open(expected_path, encoding="utf-8") as f:
        expectations = json.load(f)

    run_dir = os.path.join(OUTPUT_DIR, f"{ticket}_{datetime.now():%Y%m%d_%H%M%S}")
    os.makedirs(run_dir, exist_ok=True)

    _stub_tools(fixture_md)
    real_settings = athena.settings
    athena.settings = _EvalSettings(real_settings, run_dir)
    try:
        result = athena.run_athena_task(f"Design test cases for {ticket}", max_steps=max_steps)
    finally:
        athena.settings = real_settings

    print(f"\n{'=' * 60}\n📋 EVAL: {ticket}\n   Agent result: {result}")

    csv_files = glob.glob(os.path.join(run_dir, "*.csv"))
    if not csv_files:
        print("   ❌ FAIL — no CSV produced.")
        return False

    with open(csv_files[0], encoding="utf-8") as f:
        csv_text = f.read()
    try:
        rows = load_csv(csv_text)
    except ValueError as e:
        print(f"   ❌ FAIL — {e}")
        return False

    failures = check_rows(rows, expectations, csv_text)
    print(f"   CSV: {os.path.basename(csv_files[0])} ({len(rows)} cases)")
    if failures:
        print(f"   ❌ FAIL — {len(failures)} issue(s):")
        for f_msg in failures:
            print(f"      - {f_msg}")
        return False
    print("   ✅ PASS — all property checks passed.")
    return True


def main():
    if len(sys.argv) > 1:
        tickets = [sys.argv[1]]
    else:
        tickets = [os.path.basename(p)[:-3] for p in glob.glob(os.path.join(FIXTURES_DIR, "*.md"))]

    results = {t: run_one(t) for t in tickets}

    print(f"\n{'=' * 60}\n🏁 SCORECARD")
    for ticket, ok in results.items():
        print(f"   {'✅' if ok else '❌'} {ticket}")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    main()
