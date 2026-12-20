# -*- coding: utf-8 -*-
"""contract.acceptance_on_qa — an obligation the contract's OWN qa_isolation keeps off the
functional QA stack is never at the acceptance layer (no LLM, no git, no network).

ONODE-35 r3 (8 Nov 2026): the contract lifted the rate limiter on QA (shared_state.qa_isolation:
"QA compose sets PASSES_GET_RATE_LIMIT_MAX … high enough") and still put X1/X11 ("the 61st is
429") at the acceptance layer. Covers made Athena write rows for them, Artemis's run disputed
them, and the disputes went back to Athena — who cannot move a layer.

    python evals/test_acceptance_on_qa.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import test_obligations as to  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAILURES.append(name)


C = {
    "ticket": "ONODE-35",
    "error_contract": [
        {"condition": "no passes row with that id", "status": 404, "body": {"detail": "pass not found"}},
        {"condition": "more than PASSES_GET_RATE_LIMIT_MAX requests from one source IP", "status": 429,
         "body": {"detail": "too many requests"}},
        {"condition": "the database raises", "status": 500, "body": {"detail": "internal error"}},
    ],
    "edge_cases": ["61 requests from one IP with rotated X-API-Key -> the 61st is 429",
                   "an unknown id -> 404 pass not found"],
    "business_rules": ["the rate-limit client key is the source IP; X-API-Key is never read",
                       "the read is stateful"],
    "worked_examples": [],
    "test_layers": {"X1": "both", "X2": "both", "B2": "unit"},
    "shared_state": [{"what": "the rate limiter", "qa_isolation":
                      "QA compose sets PASSES_GET_RATE_LIMIT_MAX high enough (e.g. 1000000); the "
                      "limiter is proven by unit tests, never by hammering the shared deployment"}],
}

print("== 1. what the contract itself keeps off QA ==")
check("the variables its qa_isolation names", to.lifted_on_qa(C) == {"PASSES_GET_RATE_LIMIT_MAX"}, to.lifted_on_qa(C))
bad = to.not_on_qa(C)
check("an error that needs a lifted variable, an edge case expecting only that error's status — and the "
      "service's own fault (E3, 'the database raises')", set(bad) == {"E2", "X1", "E3"}, bad)
check("…while a 404 edge case (a status other errors also produce) stays testable", "X2" not in bad)

print("\n== 2. the save gate ==")
errs = to.acceptance_not_on_qa(C)
check("E2 (default layer both) and X1 (both) are refused with the fix named — E3 is unit by default now",
      len(errs) == 2 and all('"unit"' in e and "QA cannot show it" in e for e in errs), errs)
fixed = dict(C, test_layers={"X1": "unit", "X2": "both", "B2": "unit", "E2": "unit", "E3": "unit"})
check("…and pass once test_layers puts them at unit", to.acceptance_not_on_qa(fixed) == [], to.acceptance_not_on_qa(fixed))
check("a contract without qa_isolation is never judged", to.acceptance_not_on_qa(dict(C, shared_state=[])) == [])
check("…unless it puts the service's own fault at the acceptance layer by hand",
      [e[:2] for e in to.acceptance_not_on_qa(dict(C, shared_state=[], test_layers={"E3": "both"}))] == ["E3"])

print("\n== 2b. a fault inside the service is a unit obligation (ONODE-58/60/61, 16 Nov 2026) ==")
# Until that day this was left to the designer's skill ("NOT claimed computable — the dispute route
# names it"). Four delivered contracts followed the skill; three written in one day did not, their
# rows were automated as `ALTER TABLE passes RENAME TO …`, and another card's test died on
# `relation "passes" does not exist`. Measured on every delivered ONODE contract, the pattern reads
# exactly the seven service-fault errors and none of the gateway ones.
F = {"ticket": "ZZF-1", "error_contract": [
    {"condition": "a genuine server-side fault inside the route or its dependencies (e.g. the database throws, "
                  "an unexpected exception is raised)", "status": 500, "body": {"detail": "internal error"}},
    {"condition": "an unexpected error occurs while handling any endpoint (e.g. the database raises an error) — "
                  "the raw database message is never echoed", "status": 500, "body": {"detail": "internal error"}},
    {"condition": "payment gateway responded non-2xx, could not be reached, or its body is not JSON",
     "status": 502, "body": {"detail": "payment gateway unavailable"}},
    {"condition": "the circuit breaker is OPEN (5 consecutive gateway failures reached the threshold)",
     "status": 503, "body": {"detail": "payment gateway temporarily unavailable"}},
    {"condition": "RECONCILIATION_TOKEN is unset — the endpoint fails closed", "status": 503,
     "body": {"detail": "reconciliation is not configured"}},
    {"condition": "the database refuses a duplicate txn_id", "status": 409, "body": {"detail": "duplicate"}}]}
fo = to.fault_only(F)
check("the two 500s whose condition is the service's own fault are fault-only", set(fo) == {"E1", "E2"}, fo)
check("…a dependency QA stubs (502), a breaker (503), a missing variable (503) and a 409 are not",
      not ({"E3", "E4", "E5", "E6"} & set(fo)))
layers = {o.id: o.layer for o in to.obligations(F)}
check("they are UNIT obligations by default — a delivered contract that never said so reads right at once",
      layers["E1"] == "unit" and layers["E2"] == "unit" and layers["E3"] == "both" and layers["E6"] == "both", layers)
check("…so nothing is refused, and no acceptance row is demanded for them",
      not [e for e in to.acceptance_not_on_qa(F) if e.startswith(("E1 ", "E2 "))]
      and not [o.id for o in to.acceptance_review(F, {"TC-1": "E3", "TC-2": "E4", "TC-3": "E5", "TC-4": "E6"})["missing"]])
review = to.acceptance_review(F, {"TC-016": "E1"})
check("…and a row that cites only such an error re-proves the unit layer (the rename rows did)",
      review["unit_only"] == [("TC-016", ["E1"])], review)
errs = to.acceptance_not_on_qa(dict(F, test_layers={"E1": "both", "E2": "both"}))
errs = [e for e in errs if e.startswith(("E1 ", "E2 "))]
check("put at the acceptance layer BY HAND they are refused, saying a failing fake proves it at unit",
      len(errs) == 2 and all("failing fake" in e for e in errs), errs)

from agents.athena.agent import _validate_no_schema_change  # noqa: E402

RENAME = {"CaseID": "TC-016", "PreRequisites": "Mock POST /charge to return HTTP 200 with JSON {'status': 'SUCCESS', "
          "'txn_id': 'txn-fault-<dynamic_id>'}; Execute SQL: ALTER TABLE passes RENAME TO passes_fault_<dynamic_id>",
          "Steps": "Call POST /passes with JSON {'vehicle': 'car', 'months': 1, 'plate': 'P<dynamic_id>'}",
          "Teardown": "Execute SQL: ALTER TABLE passes_fault_<dynamic_id> RENAME TO passes"}
errs = _validate_no_schema_change([RENAME])
check("Athena: a row that renames the shared table is refused (ONODE-60 TC-016), with the way out",
      len(errs) == 1 and errs[0].startswith("[TC-016] PreRequisites changes the SCHEMA")
      and "ALTER TABLE passes RENAME TO" in errs[0] and "BLOCKED: contract gap" in errs[0], errs)
check("…a dynamic table name does not make it this row's own — DROP and TRUNCATE are refused too",
      len(_validate_no_schema_change([{"CaseID": "TC-1", "PreRequisites": "Execute SQL: TRUNCATE passes"},
                                      {"CaseID": "TC-2", "Teardown": "Execute SQL: DROP TABLE tmp_<dynamic_id>"}])) == 2)
OK_ROWS = [{"CaseID": "TC-015", "Steps": "Call POST /passes/refund-quote with JSON {'vehicle': '\\'; DROP TABLE passes;--'}",
            "PreRequisites": "Mock: None"},
           {"CaseID": "TC-005", "PreRequisites": "Execute SQL: INSERT INTO passes (plate, txn_id) VALUES ('P<dynamic_id>', 'txn_<dynamic_id>')",
            "Teardown": "Execute SQL: DELETE FROM passes WHERE plate = 'P<dynamic_id>';"}]
check("an injection payload SENT TO THE API (ONODE-4) and ordinary seed/teardown SQL are untouched",
      _validate_no_schema_change(OK_ROWS) == [], _validate_no_schema_change(OK_ROWS))

import core.guard_hooks as _gh  # noqa: E402
import core.tools.git_ops as _go  # noqa: E402
import tempfile as _tf  # noqa: E402
from core.config import settings as _s2  # noqa: E402

_ws = _tf.mkdtemp(prefix="olympus_ddl_")
os.makedirs(os.path.join(_ws, "tests", "node_demo"))
_rel = "tests/node_demo/ZZF-1.spec.ts"
DELIVERED = """import { test, expect } from "../../resources/playwright/fixtures";
test.describe("ZZF-1", () => {
  test("TC-009 the table is unavailable", async ({ api, db, dynamicId }) => {
    await db.exec(`ALTER TABLE passes RENAME TO passes_unavailable_${dynamicId};`);
    expect((await api.get("/passes/1")).status()).toBe(500);
  });
  test("TC-015 injection string is refused", async ({ api }) => {
    expect((await api.post("/passes", { data: { vehicle: "'; DROP TABLE passes;--" } })).status()).toBe(400);
  });
});
"""
_orig2 = (_go.run_git_cmd, type(_s2).AGENT_WORKSPACE)
type(_s2).AGENT_WORKSPACE = property(lambda self: _ws)
try:
    with open(os.path.join(_ws, _rel), "w", encoding="utf-8") as f:
        f.write(DELIVERED)
    _go.run_git_cmd = lambda cmd, cwd=None, **kw: "fatal: path does not exist in origin/main"
    probs = _gh._spec_schema_problems(_rel)
    check("Artemis: a NEW test that renames the table through the db fixture is refused (ONODE-58 TC-009)",
          len(probs) == 1 and "ZZF-1.spec.ts TC-009" in probs[0] and "ALTER TABLE passes RENAME TO" in probs[0]
          and "BLOCKED: contract gap" in probs[0], probs)
    check("…the injection payload in a request body is not a schema change", not any("TC-015" in p for p in probs))
    _go.run_git_cmd = lambda cmd, cwd=None, **kw: DELIVERED
    check("…a DELIVERED test nobody touched is a card's to retire, not this round's to answer for",
          _gh._spec_schema_problems(_rel) == [])
finally:
    _go.run_git_cmd = _orig2[0]
    type(_s2).AGENT_WORKSPACE = _orig2[1]

print("\n== 2b. what QA lifts is a PROJECT fact (ONODE-31 E13: a 429 that names no variable) ==")
D29 = {"ticket": "ONODE-29",
       "error_contract": [{"condition": "the per-client rate limit on POST /passes is exceeded (more than 30 requests)",
                           "status": 429, "body": {"detail": "too many requests"}},
                          {"condition": "gateway non-2xx", "status": 502, "body": {"detail": "payment gateway unavailable"}}],
       "shared_state": [{"what": "the per-client rate limiter on POST /passes (in-memory rolling 60s window)",
                         "qa_isolation": "QA compose sets PASSES_RATE_LIMIT_MAX far above the suite's volume"}]}
D16 = {"ticket": "ONODE-16",
       "error_contract": [{"condition": "the breaker is open after PAYMENT_GATEWAY_BREAKER_THRESHOLD failures",
                           "status": 502, "body": {"detail": "payment gateway unavailable"}}],
       "shared_state": [{"what": "the gateway circuit breaker", "qa_isolation": "QA sets PAYMENT_GATEWAY_BREAKER_THRESHOLD=1000000"}]}
C31 = {"ticket": "ONODE-31",
       "error_contract": [{"condition": "more than 30 requests in a rolling 60-second window from the same client",
                           "status": 429, "body": {"detail": "too many requests"}},
                          {"condition": "the gateway answers non-2xx", "status": 502, "body": {"detail": "payment gateway unavailable"}}],
       "shared_state": [{"what": "the breaker", "qa_isolation": "QA sets PAYMENT_GATEWAY_BREAKER_THRESHOLD=1000000"}]}
bad = to.not_on_qa(C31, {"ONODE-29": D29, "ONODE-16": D16})
check("a 429 no variable names is tied by the delivered card's own words for the mechanism (its shared_state.what)",
      "E1" in bad, bad)
check("…while a 502 most delivered errors answer for an inducible cause stays testable", "E2" not in bad, bad)
B = dict(C31, business_rules=["no attempt row when the gateway is not called: a 400, or a 429 while limited"])
check("a business rule listing several outcomes is not judged by one of its statuses", "B1" not in to.not_on_qa(B, {"ONODE-29": D29}))
# ONODE-86 (20 Dec 2026): E1 (the shared limiter's 429) at unit, B2 restating it stayed acceptance —
# Athena had to write a burst row, Artemis spent his round failing to trip a limiter QA lifts
B86 = dict(C31, business_rules=['The rate limit uses the SAME limiter instances as GET /passes/{id}. '
                                'A refused request answers 429 {"detail": "too many requests"} before any validation.'])
bad86 = to.not_on_qa(B86, {"ONODE-29": D29, "ONODE-16": D16})
check("a business rule whose ONLY stated outcome is the lifted 429 is not on QA", "B1" in bad86, bad86)
check("…and acceptance_not_on_qa names it with the unit move",
      any(s.startswith("B1 ") and '"B1": "unit"' in s for s in to.acceptance_not_on_qa(B86, {"ONODE-29": D29})))
B0 = dict(C31, business_rules=["the plate is compared after trim; a mismatch answers 404 like a missing pass"])
check("a business rule with an inducible outcome stays acceptance", "B1" not in to.not_on_qa(B0, {"ONODE-29": D29}))
check("a business rule that states no status is not judged",
      "B1" not in to.not_on_qa(dict(C31, business_rules=["the limiter is keyed on the source IP only"]), {"ONODE-29": D29}))

print("\n== 3. a move this rule forces does not count against revision.acceptance_kept ==")
import core.tools.apollo_client as ac  # noqa: E402
from agents.prometheus import agent as pm  # noqa: E402
_orig = ac.get_design_contract
try:
    published = dict(C, test_layers={"X1": "both", "X2": "both", "B1": "both", "B2": "unit"})
    ac.get_design_contract = lambda key: published
    # published acceptance: E1, E2, E3, X1, X2, B1 (6); the revision moves E2, X1 (forced) + E3 → 1 of 4 judged
    rev = dict(C, test_layers={"X1": "unit", "X2": "both", "B1": "both", "B2": "unit", "E2": "unit", "E3": "unit"})
    check("forced moves are not 'more than half'", pm._check_acceptance_kept(rev) == [], pm._check_acceptance_kept(rev))
    rev2 = dict(rev, test_layers=dict(rev["test_layers"], X2="unit", B1="unit"))
    check("…but moving the testable ones still is", pm._check_acceptance_kept(rev2) != [])
finally:
    ac.get_design_contract = _orig

print("\n== 3b. a Mock reply's id is this row's own (8 Nov 2026: txn_1 shared by ONODE-8 and ONODE-12) ==")
from core.config import settings as _st  # noqa: E402
_st.CURRENT_AGENT_NAME = "Athena"
from agents.athena.agent import _validate_parallel_safe  # noqa: E402
row = {"CaseID": "TC-005", "PreRequisites": "Mock POST /charge to return HTTP 200 with JSON {'status': 'SUCCESS', 'txn_id': 'txn_1'}",
       "Post-Assertions": "None"}
errs = _validate_parallel_safe([row])
check("a constant id in a Mock reply is refused", len(errs) == 1 and "txn_id='txn_1'" in errs[0], errs)
ok = dict(row, PreRequisites=row["PreRequisites"].replace("'txn_1'", "'txn_<dynamic_id>'"))
check("…'txn_<dynamic_id>' passes", _validate_parallel_safe([ok]) == [])
empty = dict(row, PreRequisites=row["PreRequisites"].replace("'txn_1'", "'  '"))
check("…an empty/whitespace id (the validation case) passes", _validate_parallel_safe([empty]) == [])

print("\n== 3d. an id an SQL seed stores is this row's own too (ONODE-46, 9 Nov 2026: ONODE-10 TC-006 'txn_1') ==")
import agents.athena.agent as _aa  # noqa: E402
_orig_u = _aa._seed_unique_cols
_aa._seed_unique_cols = lambda: {("passes", "id"), ("passes", "txn_id")}
try:
    seed = {"CaseID": "TC-006", "Post-Assertions": "None", "PreRequisites":
            "Execute SQL: INSERT INTO passes (id, vehicle, months, plate, price, txn_id, status) "
            "VALUES (<dynamic_id>, 'car', 3, 'ABC123', 4500, 'txn_1', 'ACTIVE')"}
    errs = _validate_parallel_safe([seed])
    check("a constant txn_id a seed stores in a UNIQUE column is refused, naming it",
          len(errs) == 1 and "passes.txn_id='txn_1'" in errs[0], errs)
    check("…'txn_<dynamic_id>_1' passes (the masking suffix kept)",
          _validate_parallel_safe([dict(seed, PreRequisites=seed["PreRequisites"].replace("'txn_1'", "'txn_<dynamic_id>_1'"))]) == [])
    exact = dict(seed, PreRequisites="Execute SQL: DELETE FROM passes WHERE txn_id = 'ab'; "
                 + seed["PreRequisites"].replace("'txn_1'", "'ab'"))
    check("…a value that must be EXACT (a length boundary) passes when the seed deletes it first",
          _validate_parallel_safe([exact]) == [], _validate_parallel_safe([exact]))
    ref = {"CaseID": "TC-002", "Post-Assertions": "None", "PreRequisites":
           "Execute SQL: INSERT INTO orders (user_id, product_id, status) VALUES (<dynamic_id>, 'PROD-01', 'NEW')"}
    check("…a reference to a shared row (a column the DB does not keep unique) is not judged",
          _validate_parallel_safe([ref]) == [])
    _aa._seed_unique_cols = lambda: None
    check("…without the live schema, id / txn_id are judged and a reference is not",
          len(_validate_parallel_safe([seed])) == 1 and _validate_parallel_safe([ref]) == [])
finally:
    _aa._seed_unique_cols = _orig_u

print("\n== 3e. a stack that did not answer is an outage, re-run once (ONODE-46) ==")
from core.amend_scope import stack_unresponsive  # noqa: E402
check("the liveness spec among the failures = the stack is down",
      stack_unresponsive("Repo gates: FAILED\n  health.spec.ts:3:5 › GET /health answers 200\n  ONODE-12.spec.ts:20:7 › x"))
check("…other red is not an outage", not stack_unresponsive("Repo gates: FAILED\n  ONODE-12.spec.ts:20:7 › x"))

print("\n== 3c. a variable the service fails closed without: QA runs WITH it (ONODE-42, 9 Nov 2026) ==")
C42 = {
    "ticket": "ONODE-42",
    "error_contract": [
        {"condition": "X-Reconciliation-Token header absent, empty, or not equal to RECONCILIATION_TOKEN",
         "status": 401, "body": {"detail": "unauthorized"}},
        {"condition": "RECONCILIATION_TOKEN env var is unset, empty, or whitespace-only — fails closed",
         "status": 503, "body": {"detail": "reconciliation is not configured"}},
    ],
    "edge_cases": ["X-Reconciliation-Token header absent entirely -> 401 unauthorized",
                   "RECONCILIATION_TOKEN unset -> 503 reconciliation is not configured"],
    "business_rules": ["the header must equal env RECONCILIATION_TOKEN (constant-time compare)",
                       "when RECONCILIATION_TOKEN is unset, empty, or whitespace-only, the endpoint answers 503"],
    "worked_examples": [{"input": {"token_header": "s3cret"}, "output": {"checked": 0}}],
    "test_layers": {"E2": "both", "B2": "both", "B1": "unit"},
}
check("the variable an error says it fails without is required", to.required_env(C42) == ["RECONCILIATION_TOKEN"],
      to.required_env(C42))
bad = to.not_on_qa(C42)
check("its not-set behaviour (the error, the rule, the edge case) is not on QA — the check it feeds is",
      {"E2", "B2", "X2"} <= set(bad) and not {"E1", "B1", "X1"} & set(bad), bad)
errs = to.acceptance_not_on_qa(C42)
check("…so the save gate refuses E2/B2 at acceptance", len(errs) == 2 and all("E2" in e or "B2" in e for e in errs), errs)
g = to.qa_env_gaps(C42)
check("a required variable with no qa_env value is refused, naming it", len(g) == 1 and "RECONCILIATION_TOKEN" in g[0]
      and '"qa_env"' in g[0], g)
check("…declared, it passes", to.qa_env_gaps(dict(C42, qa_env={"RECONCILIATION_TOKEN": "qa-recon"})) == [])
check("a malformed qa_env is refused", to.qa_env_gaps(dict(C42, qa_env="RECONCILIATION_TOKEN=x"))
      and to.qa_env_gaps(dict(C42, qa_env={"RECONCILIATION_TOKEN": "", "lower": "x"})).__len__() == 2)
check("a contract with no fail-closed variable needs no qa_env",
      to.required_env(C) == [] and to.qa_env_gaps(C) == [])
check("a header that is absent is not an environment variable", to.required_env(
      {"error_contract": [{"condition": "X-API-Key header missing", "status": 401, "body": {"detail": "x"}}]}) == [])

import agents.hermes.agent as hm  # noqa: E402
import tempfile  # noqa: E402
comp = os.path.join(tempfile.mkdtemp(prefix="qa_env_"), "docker-compose.qa.yml")
open(comp, "w", encoding="utf-8").write("services:\n  api:\n    environment:\n      - PORT=3000\n")
Q = dict(C42, qa_env={"RECONCILIATION_TOKEN": "qa-recon-token"})
g = hm._qa_isolation_gaps(Q, comp)
check("Hermes: a qa_env variable the compose never sets halts the deploy", len(g) == 1 and "never sets it" in g[0], g)
check("…and the value is never printed (it may be a credential)", "qa-recon-token" not in " ".join(g), g)
open(comp, "a", encoding="utf-8").write("      - RECONCILIATION_TOKEN=${RECONCILIATION_TOKEN:-other}\n")
g = hm._qa_isolation_gaps(Q, comp)
check("…set to another value, it still halts (QA's tests would be refused)", len(g) == 1 and "not to the value" in g[0], g)
open(comp, "w", encoding="utf-8").write("services:\n  api:\n    environment:\n"
                                         "      - RECONCILIATION_TOKEN=${RECONCILIATION_TOKEN:-qa-recon-token}\n")
check("…set to it (a default is enough), the deploy goes on", hm._qa_isolation_gaps(Q, comp) == [])

from agents.athena.agent import _validate_covers  # noqa: E402
fixed42 = dict(Q, test_layers={"E2": "unit", "B2": "unit", "B1": "unit", "X2": "unit"})
rows = [{"CaseID": "TC-001", "Covers": "E1"},
        {"CaseID": "TC-002", "Covers": "B1, W1"}]
errs = _validate_covers("ONODE-42.csv", rows, fixed42)
joined = " ".join(errs)
check("Athena: a unit-only row names THIS contract's acceptance ids, not a fixed example",
      "this contract's are: E1" in joined and '("B1, W3")' not in joined, errs)
check("…the happy-path allowance when there is no acceptance B, and the BLOCKED way out",
      "worked example ALONE" in joined and "BLOCKED: contract gap" in joined, errs)
check("…and the happy path citing its worked example alone is accepted",
      _validate_covers("ONODE-42.csv", [rows[0], {"CaseID": "TC-002", "Covers": "W1"}], fixed42) == [])

print("\n== 4. registered and declared ==")
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402
check("contract.acceptance_on_qa is registered and Prometheus declares it",
      "contract.acceptance_on_qa" in REGISTRY and "contract.acceptance_on_qa" in load_role("Prometheus").guardrails)
check("contract.qa_env_declared is registered and Prometheus declares it",
      "contract.qa_env_declared" in REGISTRY and "contract.qa_env_declared" in load_role("Prometheus").guardrails)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ acceptance-on-QA checks passed")
