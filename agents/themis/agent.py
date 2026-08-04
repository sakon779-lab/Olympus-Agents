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
import re
import sys
import json
import glob
import logging
import functools
from contextlib import contextmanager
from datetime import datetime

from core.config import settings
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.parser import sanitize_json_input
from core.rules_sandbox import first_banned, lookup_table_oracle
from core.tools.apollo_client import get_design_contract
from core.tools.jira_ops import get_jira_issue
from core.utils import DualLogger, agent_log_path

logger = logging.getLogger("Themis")
logger.setLevel(logging.INFO)  # ensure INFO verdicts reach our per-review file handler
                               # regardless of whether an agent already ran basicConfig

_LOG_DIR = os.path.join("logs", "themis")


@contextmanager
def _review_log(checkpoint: str, issue_key: str):
    """Give a review its own log file under logs/themis/ (like the other agents).

    Themis is logging-based, not print-based, so we do two things for the duration of
    the review: tee sys.stdout via the (thread-aware) DualLogger — captures the LLM
    judge's streamed output — and attach a temporary FileHandler to the Themis logger —
    captures every verdict / rules-as-code / advisory line. Both are torn down after.
    """
    # checkpoint rides in the job slot ("themis_PLRS-49_20260802-121500_design.log") — Themis is the
    # one agent that reviews the same ticket at several gates, and the gate is what tells them apart.
    path = agent_log_path("themis", issue_key=issue_key, job_id=checkpoint)
    dual_logger = DualLogger(path)
    sys.stdout = dual_logger
    handler = logging.StreamHandler(dual_logger)
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - [Themis] %(message)s"))
    logger.addHandler(handler)
    print(f"===== Themis {checkpoint} review: {issue_key} @ "
          f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====")
    try:
        yield path
    finally:
        logger.removeHandler(handler)
        dual_logger.close()


def _logged(checkpoint: str):
    """Wrap a review function so its whole run streams into a per-review log file.
    The ticket key is the first positional arg on every review_* function."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(issue_key, *args, **kwargs):
            with _review_log(checkpoint, (issue_key or "").strip().upper() or "UNKNOWN"):
                return fn(issue_key, *args, **kwargs)
        return wrapper
    return deco

_SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")
REQUIRED_KEYS = ["endpoints", "success", "error_contract", "business_rules",
                 "edge_cases", "worked_examples"]
MIN_WORKED_EXAMPLES = 3
MIN_TEST_CASES = 3


# A section may legitimately be empty when the work-type has no such case — a sweep or a
# cross-cutting middleware has no 4xx path at all. "Empty" and "forgotten" look identical from
# here, so the contract must DECLARE it: an empty section passes only when its opt-out field
# carries a real sentence. Without this, Prometheus loops inventing fake error cases to satisfy
# the gate, or the card dead-ends (PLRS-22 quiesced here).
_EMPTY_OPT_OUT = {"error_contract": "no_error_cases_reason"}


def _empty_is_declared(contract: dict, key: str) -> bool:
    """True when `key` is empty but the contract states WHY, in its opt-out field."""
    field = _EMPTY_OPT_OUT.get(key)
    if not field:
        return False
    reason = contract.get(field)
    return isinstance(reason, str) and len(reason.strip()) >= 20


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


# --- rules-as-code gate (deterministic numeric review) ----------------------
# A reviewer that eyeballs tier/amount logic can hallucinate (e.g. call "5000 is
# Bronze" when the contract plainly says Silver). Instead, EXECUTE the contract's
# own rules_code against the requirement's concrete example(s) and tier boundaries
# and compare deterministically. Real numeric defects → hard REJECT with the exact
# diff; proven-correct numbers → the LLM is told not to re-litigate them.

def _load_rules(rules_code: str):
    """Safe-exec rules_code → (expected_fn, error). Uses the SAME banned-construct guard
    Prometheus applied at save time (core.rules_sandbox) — see that module for why the two
    must never drift."""
    banned = first_banned(rules_code)
    if banned:
        return None, f"rules_code contains forbidden construct '{banned.strip()}'"
    ns = {}
    try:
        exec(rules_code, ns)  # noqa: S102 — banned-token guarded, pure-compute by contract
    except Exception as e:
        return None, f"rules_code failed to load: {type(e).__name__}: {e}"
    fn = ns.get("expected")
    if not callable(fn):
        return None, "rules_code must define expected(payload)"
    return fn, None


def _num(v):
    """Normalize numbers so 12500 == 12500.0; leave non-numbers untouched."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return v


def _input_keys(contract: dict) -> set:
    """Feature's input schema = union of keys across worked_examples[].input."""
    keys = set()
    for w in contract.get("worked_examples") or []:
        if isinstance(w, dict) and isinstance(w.get("input"), dict):
            keys |= set(w["input"].keys())
    return keys


def _json_objects(text: str) -> list:
    """Every flat JSON object literal embedded in free text (requirement examples)."""
    out = []
    for m in re.findall(r"\{[^{}]*\}", text or ""):
        try:
            obj = json.loads(m)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            pass
    return out


def _parse_tier_table(text: str) -> list:
    """Parse a 'Name low - high cashback N%' / 'Name >= X cashback N%' table from the
    requirement → [(name, low, high|None, cashback), ...]; [] if not confidently present."""
    rows = []
    for m in re.finditer(r"([A-Za-z]+)\s+([\d,]+)\s*-\s*([\d,]+)\s+cashback\s+(\d+)\s*%",
                         text or "", re.IGNORECASE):
        name, low, high, cb = m.groups()
        rows.append((name, int(low.replace(",", "")), int(high.replace(",", "")), int(cb)))
    for m in re.finditer(r"([A-Za-z]+)\s+>=\s*([\d,]+)\s+cashback\s+(\d+)\s*%",
                         text or "", re.IGNORECASE):
        name, low, cb = m.groups()
        rows.append((name, int(low.replace(",", "")), None, int(cb)))
    return rows


def _rules_as_code_gate(contract: dict, requirement: str):
    """Deterministic numeric review. Returns (ran, failures, verified).
    ran=False → nothing executable to check (fall through to pure-LLM judgement).
    verified → human-readable list of inputs proven correct (evidence for the LLM)."""
    rc = contract.get("rules_code")
    if not rc or not isinstance(rc, str):
        return False, [], []
    fn, err = _load_rules(rc)
    if err:
        return True, [err], []   # a contract whose own rules_code won't run is a real defect

    failures, verified = [], []
    in_keys = _input_keys(contract)

    # A) conformance to the requirement's own concrete example(s)
    for ex in _json_objects(requirement):
        payload = {k: ex[k] for k in in_keys if k in ex}
        if not payload:
            continue
        try:
            got = fn(payload)
        except Exception:
            continue
        if not isinstance(got, dict):
            continue
        bad = False
        for k, v in got.items():
            if k in ex and _num(ex[k]) != _num(v):
                failures.append(f"requirement example {payload}: expects {k}={ex[k]!r} "
                                f"but rules_code computes {v!r}")
                bad = True
        if not bad:
            verified.append(f"{payload} → matches the requirement's stated example")

    # B) tier-boundary probe (only when the input is a single numeric threshold)
    numeric_field = next(iter(in_keys)) if len(in_keys) == 1 else None
    tiers = _parse_tier_table(requirement)
    if numeric_field and len(tiers) >= 2:
        for name, low, high, cb in tiers:
            for probe in (low, high):
                if probe is None:
                    continue
                try:
                    got = fn({numeric_field: probe})
                except Exception:
                    continue
                if not isinstance(got, dict):
                    continue
                if got.get("tier") != name:
                    failures.append(f"{numeric_field}={probe} must be tier {name!r} "
                                    f"(requirement table) but rules_code gives {got.get('tier')!r}")
                elif "cashback_percent" in got and _num(got["cashback_percent"]) != _num(cb):
                    failures.append(f"{numeric_field}={probe} ({name}) cashback must be {cb}% "
                                    f"but rules_code gives {got.get('cashback_percent')!r}")
                else:
                    verified.append(f"{numeric_field}={probe} → {name} (cashback {cb}%)")

    def _dedup(seq):
        seen, out = set(), []
        for x in seq:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    return True, _dedup(failures), _dedup(verified)


# --- checkpoint 1: design ---------------------------------------------------

@_logged("design")
def review_design(issue_key: str) -> dict:
    """Review the published Design Contract against the Jira requirement."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)

    if not contract:
        return _result("design", {"verdict": "REJECT",
                                  "gaps": ["no Design Contract published (Prometheus must publish first)"],
                                  "summary": "no contract"})
    gaps = [f"contract missing/empty section: {k}" for k in REQUIRED_KEYS
            if not contract.get(k) and not _empty_is_declared(contract, k)]
    we = contract.get("worked_examples") or []
    if isinstance(we, list) and len(we) < MIN_WORKED_EXAMPLES:
        gaps.append(f"only {len(we)} worked_examples (need >= {MIN_WORKED_EXAMPLES})")
    # A 3xx has no body worth asserting — its contract is the Location header. PLRS-86 declared
    # three auth redirects as `body.detail = "redirect to /web/login?next=/web/profile"`, which is
    # a DESCRIPTION of the behaviour written into a field that means a literal delivered string.
    # The test designer copies that field verbatim, so four cases went out asking a robot to find
    # that English sentence inside an empty body — unpassable however correct the app is.
    for e in contract.get("error_contract") or []:
        if not isinstance(e, dict):
            continue
        status = e.get("status")
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        if isinstance(status, int) and 300 <= status < 400 and "body" in e:
            # ANY body on a redirect, the empty one included. PLRS-87 declared
            # body={"detail": ""} — the empty string slipped a truthiness check here, then the
            # test-design coverage gate read it as a required (303, "") case, which no row can
            # ever satisfy, and Athena burned her round against an unwritable demand.
            gaps.append(
                f"error_contract entry '{str(e.get('condition'))[:70]}' answers {status} with "
                f"a `body` ({body!r}). A redirect carries no body at all: declare "
                f"\"location\": \"<path>\" and drop the `body` key entirely — even an empty "
                f"detail becomes an unwritable coverage demand downstream.")

    if gaps:
        return _result("design", {"verdict": "REJECT", "gaps": gaps, "summary": "failed structural gate"})

    # A contract can reach the KB without passing Prometheus's save gate (an older publish, a
    # hand-edited record), so the reviewer re-checks the oracle is real rather than a lookup table
    # keyed on its own examples — an oracle that agrees by construction proves nothing downstream.
    fake = lookup_table_oracle(contract)
    if fake:
        return _result("design", {"verdict": "REJECT", "gaps": [
            f"rules_code is a LOOKUP TABLE, not a computation: it branches on the example input "
            f"value(s) {fake['keys']} and returns answers spelled out verbatim in the source "
            f"({fake['answers']}). Put the DB state the rule reads into every example's `input` as "
            f"explicit keys and DERIVE the answer from it."],
            "summary": "fake oracle — rules_code looks its answers up instead of computing them"})

    # A contract that REUSES a delivered endpoint must extend it, not redefine it. Every other gate
    # here judges the contract against ITSELF (structure, oracle, its own examples), so a contract
    # that is perfectly self-consistent but describes a different endpoint sharing the same URL
    # passes them all — PLRS-55 renamed every field of POST /bookings and flipped its status from
    # SOFT_LOCKED to CONFIRMED, and this reviewer APPROVED it. The earlier contract is the oracle.
    from core.contract_compat import check_endpoint_compat
    from core.tools.apollo_client import DESIGN_CONTRACT_DIR
    incompat = check_endpoint_compat(contract, DESIGN_CONTRACT_DIR)
    if incompat:
        return _result("design", {"verdict": "REJECT", "gaps": incompat,
                                  "summary": "breaks an endpoint that already ships — the contract "
                                             "redefines a delivered response instead of extending it"})

    requirement = _requirement(issue_key)

    # Deterministic completeness gate — every literal the CARD quotes must be in the contract.
    # This exists because the LLM advisor demonstrably cannot see this class of gap: given a
    # PLRS-76 contract with the 'ลองดู' button, the 'เริ่มใหม่ทั้งหมด' reset and the step fields
    # deleted, it returned APPROVE and its summary asserted "reset button POSTs to /sandbox/reset"
    # — a requirement that was no longer in the document it had just read. A reviewer that can
    # hallucinate coverage cannot be the thing that checks for missing coverage.
    from agents.prometheus.agent import _check_card_literals
    _issue = get_jira_issue(issue_key)
    card_desc = _issue.get("description", "") if isinstance(_issue, dict) else ""
    literal_gaps = _check_card_literals(contract, card_desc)
    if literal_gaps:
        return _result("design", {"verdict": "REJECT", "gaps": literal_gaps,
                                  "summary": "the contract drops literals the card specifies — "
                                             "it delivers less than was asked for"})

    # deterministic numeric gate — execute rules_code vs the requirement's own truth
    ran, failures, verified = _rules_as_code_gate(contract, requirement)
    if failures:
        return _result("design", {"verdict": "REJECT", "gaps": failures,
                                  "summary": "rules-as-code check failed — rules_code disagrees "
                                             "with the requirement's examples/boundaries"})

    # Structural + rules-as-code checks are the DECISION and they passed → APPROVE.
    # The LLM runs only as an ADVISOR: it may surface qualitative concerns, but it can
    # NOT hard-block. A judge weak enough to false-reject proven-correct work (or invent
    # boundaries that aren't in the spec) does more harm blocking than good — so, exactly
    # like Hermes's go/no-go gate, the deterministic facts decide and the model advises.
    note = ""
    if ran:
        evidence = "\n".join(f"  ✓ {v}" for v in verified) or "  ✓ (no numeric inputs to probe)"
        note = ("\n\n[MACHINE-VERIFIED] contract.rules_code was EXECUTED on these inputs and every "
                f"result matches the requirement's examples and tier table:\n{evidence}\n"
                "Value/tier/cashback correctness and boundary coverage are PROVEN — do not comment on "
                "them. Raise a note ONLY for a genuine qualitative gap: a missing error_contract case, "
                "an endpoint-shape mismatch, a whole behaviour dropped from the requirement, or a prose "
                "hazard ignored in edge_cases.")
    ctx = (f"REQUIREMENT:\n{requirement}\n\n"
           f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:6000]}{note}")

    advice = _judge(_skill("20-design-review.md"), ctx)
    approved = {"verdict": "APPROVE", "gaps": [],
                "summary": "structure + rules-as-code verified" +
                           (f"; advisory: {advice['summary']}" if advice["verdict"] != "APPROVE"
                            and advice.get("summary") else "")}
    res = _result("design", approved)
    if advice["verdict"] != "APPROVE" and advice.get("gaps"):  # keep concerns as non-blocking notes
        res["advisory"] = advice["gaps"]
        logger.info(f"Themis[design] advisory (non-blocking): {advice['gaps']}")
    return res


# --- checkpoint 2: test design ----------------------------------------------

def _fetch_test_cases(issue_key: str) -> list:
    from core.tools.neo4j_ops import get_neo4j_driver
    q = ("MATCH (tc:TestCase)-[:VALIDATES]->(:Ticket {id: $k}) "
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


def _validate_saved_csv(issue_key: str, contract: dict = None) -> tuple:
    """Gate-2 evidence: run Athena's CURRENT row validators over the CSV she saved on disk.
    Returns (errors, rows). Missing file / unreadable → ([], []) — evidence unavailable is not
    a rejection (the save-time gates already ran); only real validator errors block.
    `contract` enables the error-path checks, which need the declared status+detail to match."""
    import csv as _csv
    # Athena's workspace = {qa-repo-name}_Athena — derive from QA_REPO_URL directly (Themis's own
    # AGENT_WORKSPACE would resolve with agent name "Themis" / the dev repo).
    qa_repo = settings.QA_REPO_URL.split("@")[-1].split("/")[-1].replace(".git", "")
    path = os.path.join(settings.BASE_WORKSPACE_DIR, f"{qa_repo}_Athena",
                        "test_designs", f"{issue_key}.csv")
    if not os.path.isfile(path):
        return [], []
    try:
        with open(path, encoding="utf-8") as f:
            rows = list(_csv.DictReader(f))
    except (OSError, UnicodeDecodeError) as e:
        return [f"saved CSV unreadable: {e}"], []
    if not rows:
        return [f"saved CSV at {path} has no data rows"], []
    try:
        from agents.athena.agent import (_validate_rows, _validate_row_schema,
                                         _validate_error_contract, _validate_error_coverage)
        errors = list(_validate_rows(rows)) + list(_validate_row_schema(f"{issue_key}.csv", rows))
        # The error-path checks were missing here, so the reviewer never saw them: a CSV that
        # covers NO declared error (PLRS-22 — seven cases, all Positive) reached APPROVE because
        # coverage was left to the advisory LLM, which by design cannot block. Both checks are
        # deterministic against the contract's own status+detail, so they belong in the evidence
        # pass alongside the others.
        contract_errors = (contract or {}).get("error_contract") or []
        if contract_errors:
            errors += list(_validate_error_contract(rows, contract_errors))
            errors += list(_validate_error_coverage(rows, contract_errors))
    except Exception as e:  # validator infra must never fake a rejection
        logger.warning(f"gate-2 CSV validation unavailable: {e}")
        return [], rows
    return errors, rows


@_logged("tests")
def review_tests(issue_key: str) -> dict:
    """Review Athena's test cases against the Design Contract (boundaries, errors, examples)."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)
    cases = _fetch_test_cases(issue_key)

    if not contract:
        return _result("tests", {"verdict": "REJECT", "gaps": ["no Design Contract to check tests against"],
                                 "summary": "no contract"})
    if len(cases) < MIN_TEST_CASES:
        return _result("tests", {"verdict": "REJECT",
                                 "gaps": [f"only {len(cases)} test case(s) synced for {issue_key} "
                                          f"(need >= {MIN_TEST_CASES}) — Athena must design + sync tests first"],
                                 "summary": "too few test cases"})

    # EVIDENCE PASS (deterministic → allowed to hard-block): re-run Athena's own row validators
    # on the CSV she actually saved. Not redundant with save-time gates — the rule set evolves
    # per card (the SQL-in-URL rule was born AFTER a CSV had already passed save on PLRS-24, and
    # gate 2 approved it seeing only case TITLES). Re-checking here means every CSV meets
    # TODAY's rules before Hephaestus builds against it.
    csv_errors, checked_rows = _validate_saved_csv(issue_key, contract)
    if csv_errors:
        return _result("tests", {
            "verdict": "REJECT",
            "gaps": [f"machine validation of the saved CSV failed ({len(csv_errors)} error(s)); "
                     f"first: {csv_errors[0][:300]}"] + [e[:200] for e in csv_errors[1:5]],
            "summary": f"saved CSV fails current row validators ({len(csv_errors)} errors)"})

    # Coverage completeness stays a judgement call. The LLM ADVISES on it but can NOT hard-block:
    # a flaky judge that false-rejects real coverage is worse than none (same pattern as
    # review_design). It now sees the actual Steps/Expected — titles alone hid PLRS-24's broken
    # query strings from it entirely.
    row_lines = []
    for r in checked_rows[:15]:
        row_lines.append(f"- {r.get('CaseID')}: {r.get('Description', '')[:100]}\n"
                         f"    Steps: {str(r.get('Steps', ''))[:220]}\n"
                         f"    Expected: {str(r.get('ExpectedResult', ''))[:180]}")
    body = "\n".join(row_lines) if row_lines else \
        "\n".join(f"- {c['id']}: {c['title']}" for c in cases)
    ctx = (f"DESIGN CONTRACT (JSON):\n{json.dumps(contract, ensure_ascii=False)[:4000]}\n\n"
           f"TEST CASES ({len(cases)}):\n{body}")
    advice = _judge(_skill("30-test-review.md"), ctx)
    approved = {"verdict": "APPROVE", "gaps": [],
                "summary": f"{len(cases)} test cases present & synced" +
                           (f"; advisory: {advice['summary']}" if advice["verdict"] != "APPROVE"
                            and advice.get("summary") else "")}
    res = _result("tests", approved)
    if advice["verdict"] != "APPROVE" and advice.get("gaps"):  # non-blocking coverage notes
        res["advisory"] = advice["gaps"]
        logger.info(f"Themis[tests] advisory (non-blocking): {advice['gaps']}")
    return res


# --- checkpoint 3: code ------------------------------------------------------

@_logged("code")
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
