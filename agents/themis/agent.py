"""Themis — the Reviewer agent (tier-2 quality gate).

Themis judges other agents' work at multiple checkpoints, against the requirement and the
Design Contract — the kind of judgement that can't be fully encoded as a validator:

    review_design(key)   Prometheus's Design Contract vs the Jira requirement
    review_tests(key)     Athena's test cases vs the contract's boundaries/errors/examples
    review_code(key, chg) Hephaestus's change vs the contract

Each review runs a deterministic structural gate first (fast, free), then an LLM judgement
guided by the criteria in skills/*.md. It FAILS CLOSED: if the artifact is missing or the
LLM is unavailable/unparseable, the verdict is REJECT — never a false approve. Reasons are
always returned so the producing agent can fix the exact gap.

As an A2A node Themis consumes `design.ready` and emits `design.approved` / `design.rejected`;
review_tests / review_code are on-demand capabilities (MCP tools / direct calls).
"""
import os
import json
import glob
import logging

from core.config import settings
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.parser import sanitize_json_input
from core.tools.apollo_client import get_design_contract
from core.tools.jira_ops import get_jira_issue

logger = logging.getLogger("Themis")

_SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")
REQUIRED_KEYS = ["endpoints", "success", "error_contract", "business_rules",
                 "edge_cases", "worked_examples"]
MIN_WORKED_EXAMPLES = 3


def _skill(filename: str) -> str:
    """Load one review-criteria skill file (empty string if absent)."""
    try:
        with open(os.path.join(_SKILLS_DIR, filename), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


_PRINCIPLES = _skill("10-role-and-principles.md")


def _judge(criteria: str, context: str) -> dict:
    """Single-shot LLM verdict guided by `criteria`. Fails closed to REJECT.
    Returns {verdict, gaps, summary}."""
    prompt = [
        {"role": "system", "content":
            f"{_PRINCIPLES}\n\n{criteria}\n\n"
            'Reply with STRICT JSON only: {"verdict": "APPROVE" or "REJECT", '
            '"gaps": ["..."], "summary": "one line"}.'},
        {"role": "user", "content": context},
    ]
    try:
        raw = query_qwen_with_retry(prompt, agent="Themis", temperature=0.0, think=False)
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


def _result(checkpoint: str, verdict_obj: dict) -> dict:
    approved = verdict_obj["verdict"] == "APPROVE"
    logger.info(f"Themis[{checkpoint}] {verdict_obj['verdict']}: {verdict_obj['summary']} "
                f"| gaps={verdict_obj['gaps']}")
    return {"checkpoint": checkpoint, "approved": approved, "verdict": verdict_obj["verdict"],
            "gaps": verdict_obj["gaps"], "summary": verdict_obj["summary"]}


def _requirement(issue_key: str) -> str:
    issue = get_jira_issue(issue_key)
    if isinstance(issue, dict) and issue.get("success"):
        return issue.get("ai_content", "")
    return f"(could not fetch requirement for {issue_key})"


# --- checkpoint 1: design ---------------------------------------------------

def review_design(issue_key: str) -> dict:
    """Review the published Design Contract against the Jira requirement."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)

    if not contract:
        return _result("design", {"verdict": "REJECT",
                                  "gaps": ["no Design Contract published (Prometheus must publish first)"],
                                  "summary": "no contract"})
    gaps = [f"contract missing/empty section: {k}" for k in REQUIRED_KEYS if not contract.get(k)]
    we = contract.get("worked_examples") or []
    if isinstance(we, list) and len(we) < MIN_WORKED_EXAMPLES:
        gaps.append(f"only {len(we)} worked_examples (need >= {MIN_WORKED_EXAMPLES})")
    if gaps:
        return _result("design", {"verdict": "REJECT", "gaps": gaps, "summary": "failed structural gate"})

    ctx = (f"REQUIREMENT:\n{_requirement(issue_key)}\n\n"
           f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:6000]}")
    return _result("design", _judge(_skill("20-design-review.md"), ctx))


# --- checkpoint 2: test design ----------------------------------------------

def _fetch_test_cases(issue_key: str) -> list:
    from core.tools.neo4j_ops import get_neo4j_driver
    q = ("MATCH (tc:TestCase)-[:VALIDATES]->(:JiraTicket {issue_key: $k}) "
         "RETURN tc.tc_id AS id, tc.title AS title ORDER BY tc.tc_id")
    driver = get_neo4j_driver()
    try:
        with driver.session() as s:
            return [{"id": r["id"], "title": r["title"]} for r in s.run(q, k=issue_key)]
    except Exception as e:
        logger.warning(f"fetch test cases failed for {issue_key}: {e}")
        return []
    finally:
        driver.close()


def review_tests(issue_key: str) -> dict:
    """Review Athena's test cases against the Design Contract (boundaries, errors, examples)."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)
    cases = _fetch_test_cases(issue_key)

    if not contract:
        return _result("tests", {"verdict": "REJECT", "gaps": ["no Design Contract to check tests against"],
                                 "summary": "no contract"})
    if not cases:
        return _result("tests", {"verdict": "REJECT",
                                 "gaps": [f"no TestCase nodes found for {issue_key} "
                                          f"(Athena must design + sync tests first)"],
                                 "summary": "no test cases"})

    ctx = (f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:4000]}\n\n"
           f"TEST CASES ({len(cases)}):\n" + "\n".join(f"- {c['id']}: {c['title']}" for c in cases))
    return _result("tests", _judge(_skill("30-test-review.md"), ctx))


# --- checkpoint 3: code ------------------------------------------------------

def review_code(issue_key: str, changes: str) -> dict:
    """Review a code change (diff / summary of edited files) against the Design Contract."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)

    if not contract:
        return _result("code", {"verdict": "REJECT", "gaps": ["no Design Contract to check code against"],
                                "summary": "no contract"})
    if not (changes or "").strip():
        return _result("code", {"verdict": "REJECT", "gaps": ["no code change provided to review"],
                                "summary": "empty change"})

    ctx = (f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:4000]}\n\n"
           f"CODE CHANGE:\n{changes[:6000]}")
    return _result("code", _judge(_skill("40-code-review.md"), ctx))


# --- runner entrypoint ------------------------------------------------------

def run_themis_task(task: str) -> str:
    """CLI/runner entry — defaults to a design review of the ticket key found in `task`."""
    import re
    settings.CURRENT_AGENT_NAME = "Themis"
    m = re.search(r"[A-Z]+-\d+", (task or "").upper())
    if not m:
        return "Error: no Jira ticket key found in the task."
    res = review_design(m.group(0))
    return json.dumps(res, ensure_ascii=False, indent=2)
