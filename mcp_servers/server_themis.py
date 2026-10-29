import sys
import os
import logging
import contextlib
import threading
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# ------------------------------------------------------------------
# 🔇 SILENCE MODE & LOGGING (keep MCP stdio clean)
# ------------------------------------------------------------------
logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)

current_file_path = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(current_file_path))
sys.path.append(project_root)

from core.config import ENV_FILE  # ที่เดียวที่รู้ว่า .env อยู่ไหน (worktree ต้องอ่านของ checkout หลัก)
load_dotenv(ENV_FILE)

# ✅ Force identity BEFORE importing agent (Themis resolves its own model via get_llm_config)
from core.config import settings
settings.CURRENT_AGENT_NAME = "Themis"

try:
    from agents.themis.agent import review_design, review_tests, review_code
    sys.stderr.write("✅ [DEBUG] Themis Agent imported successfully.\n")
except ImportError as e:
    sys.stderr.write(f"❌ [DEBUG] Error importing Themis: {e}\n")
    sys.exit(1)

mcp = FastMCP("Olympus - Themis")


@contextlib.contextmanager
def redirect_stdout_to_stderr():
    original_stdout = sys.stdout
    try:
        sys.stdout = sys.stderr
        yield
    finally:
        sys.stdout = original_stdout


def _fmt(res: dict) -> str:
    icon = "✅ APPROVE" if res.get("approved") else "⛔ REJECT"
    gaps = res.get("gaps") or []
    body = f"{icon} — {res.get('checkpoint')} review\nSummary: {res.get('summary','')}"
    if gaps:
        body += "\nGaps:\n" + "\n".join(f"  • {g}" for g in gaps)
    return body


# Reviews are single-shot (one LLM judgement), so the tools are synchronous — Claude waits
# for the verdict rather than polling a job id.
@mcp.tool()
def review_design_contract(issue_key: str) -> str:
    """Themis (tier-2 reviewer) judges a ticket's published Design Contract against the Jira
    requirement — APPROVE only if every rule, boundary, and worked example is covered.
    Fails closed (REJECT) if the contract is missing or the reviewer is unavailable.

    Args:
        issue_key: The Jira Ticket ID (e.g., SCRUM-37)
    """
    with redirect_stdout_to_stderr():
        return _fmt(review_design(issue_key))


@mcp.tool()
def review_test_coverage(issue_key: str) -> str:
    """Themis judges whether Athena's test cases adequately cover the Design Contract
    (every boundary, error case, and worked example exercised). Requires the test cases to
    be synced to the knowledge graph first.

    Args:
        issue_key: The Jira Ticket ID (e.g., SCRUM-37)
    """
    with redirect_stdout_to_stderr():
        return _fmt(review_tests(issue_key))


@mcp.tool()
def review_code_change(issue_key: str, changes: str) -> str:
    """Themis judges whether a code change implements the Design Contract (endpoints, rules,
    boundaries, error handling) and stays in scope — tier-2 review before a human merges.

    Args:
        issue_key: The Jira Ticket ID (e.g., SCRUM-37)
        changes: The diff or a summary of the edited files/functions to review
    """
    with redirect_stdout_to_stderr():
        return _fmt(review_code(issue_key, changes))


if __name__ == "__main__":
    try:
        from core.llm_client import warmup_ollama
        threading.Thread(target=lambda: warmup_ollama(agent_name="Themis"), daemon=True).start()
    except Exception as _warmup_err:
        sys.stderr.write(f"⚠️ Warmup thread failed to start: {_warmup_err}\n")

    mcp.run()
