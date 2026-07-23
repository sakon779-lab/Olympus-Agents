"""Reviewer node — tier-2 review that rules-as-code can't cover.

In the 3-tier model (in-agent guardrails -> reviewer -> human at merge), this is tier 2:
it judges whether Prometheus's Design Contract actually and completely covers the Jira
requirement — the kind of judgement you can't fully encode as a validator.

Runs as an A2A node: consumes `design.ready`, emits `design.approved` / `design.rejected`.
Two gates, in order:
  1. deterministic structural gate (fast, free) — contract exists + has the required
     sections + enough worked examples; a miss hard-rejects with a specific reason.
  2. LLM judgement over requirement-vs-contract — REJECT if an acceptance example is
     unaddressed, a boundary is wrong, or an error case is missing.
Approve only if both pass. It fails CLOSED: if the reviewer LLM is unavailable, the
verdict is REJECT (never a false approve). Reasons are always surfaced on the event.
"""
import json
import logging

from core.config import settings
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.parser import sanitize_json_input
from core.tools.apollo_client import get_design_contract
from core.tools.jira_ops import get_jira_issue

logger = logging.getLogger("Reviewer")

# sections a trustworthy Design Contract must carry (Prometheus produces these)
REQUIRED_KEYS = ["endpoints", "success", "error_contract", "business_rules",
                 "edge_cases", "worked_examples"]
MIN_WORKED_EXAMPLES = 3


def _structural_gate(contract: dict) -> list:
    """Deterministic checks. Returns a list of gaps (empty = pass)."""
    if not contract:
        return ["no Design Contract published in the knowledge base "
                "(Prometheus must save + publish it first)"]
    gaps = [f"contract missing/empty section: {k}" for k in REQUIRED_KEYS if not contract.get(k)]
    we = contract.get("worked_examples") or []
    if isinstance(we, list) and len(we) < MIN_WORKED_EXAMPLES:
        gaps.append(f"only {len(we)} worked_examples (need >= {MIN_WORKED_EXAMPLES} "
                    f"to trust the oracle)")
    return gaps


def _llm_review(requirement: str, contract: dict) -> dict:
    """LLM judgement — returns {verdict, gaps, summary}. Fails closed to REJECT."""
    prompt = [
        {"role": "system", "content":
            "You are a senior reviewer. Judge ONLY whether the Design Contract fully and "
            "correctly covers the requirement. Do NOT rewrite it. Reply with STRICT JSON: "
            '{"verdict": "APPROVE" or "REJECT", "gaps": ["..."], "summary": "one line"}. '
            "REJECT if any acceptance example is unaddressed, a boundary value is wrong, an "
            "error case is missing, or the endpoint/response shape contradicts the requirement."},
        {"role": "user", "content":
            f"REQUIREMENT:\n{requirement}\n\n"
            f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:6000]}"},
    ]
    try:
        raw = query_qwen_with_retry(prompt, agent="Reviewer", temperature=0.0, think=False)
    except LLMQueryError as e:
        return {"verdict": "REJECT", "gaps": [f"reviewer LLM unavailable: {e}"],
                "summary": "LLM error — failing closed"}
    try:
        data = json.loads(sanitize_json_input(raw))
    except Exception:
        return {"verdict": "REJECT", "gaps": ["reviewer output was not valid JSON"],
                "summary": "parse error — failing closed"}
    verdict = "APPROVE" if str(data.get("verdict", "")).upper() == "APPROVE" else "REJECT"
    return {"verdict": verdict, "gaps": data.get("gaps") or [], "summary": data.get("summary", "")}


def review_design(issue_key: str) -> dict:
    """Review the published Design Contract for a ticket.

    Returns {approved: bool, verdict, gaps: [...], summary}.
    """
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Reviewer"

    contract = get_design_contract(issue_key)
    struct_gaps = _structural_gate(contract)
    if struct_gaps:
        logger.warning(f"Reviewer REJECT {issue_key} (structural): {struct_gaps}")
        return {"approved": False, "verdict": "REJECT", "gaps": struct_gaps,
                "summary": "failed structural gate"}

    issue = get_jira_issue(issue_key)
    requirement = issue.get("ai_content", "") if isinstance(issue, dict) and issue.get("success") \
        else f"(could not fetch requirement for {issue_key})"

    review = _llm_review(requirement, contract)
    approved = review["verdict"] == "APPROVE"
    logger.info(f"Reviewer {review['verdict']} {issue_key}: {review['summary']} "
                f"| gaps={review['gaps']}")
    return {"approved": approved, "verdict": review["verdict"],
            "gaps": review["gaps"], "summary": review["summary"]}
