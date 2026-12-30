# -*- coding: utf-8 -*-
"""OLY-57: a QA-isolation claim is checked against the QA compose when the contract is SAVED.

ONODE-106 (29 Dec 2026): a revision wrote that the QA compose sets "a high RATE_LIMIT value". No such
variable exists — the compose sets PASSES_GET_RATE_LIMIT_MAX. Only Hermes checked (deploy.qa_isolation),
after the PR had merged: Liquibase ran, the deploy halted, main stayed red for another design round.
No network, no git: the compose read is stubbed.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import qa_isolation as qi  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


COMPOSE = """services:
  api:
    environment:
      - DATABASE_URL=postgres://qa
      - PASSES_RATE_LIMIT_MAX=${PASSES_RATE_LIMIT_MAX:-1000000}
      - PASSES_GET_RATE_LIMIT_MAX=${PASSES_GET_RATE_LIMIT_MAX:-1000000}
      - PASSES_RATE_LIMIT_GLOBAL_MAX=${PASSES_RATE_LIMIT_GLOBAL_MAX:-1000000}
"""
WHAT = "the per-client rate limiter on POST /passes/{id}/cancel"
BAD = {"ticket": "ONODE-106", "shared_state": [{"what": WHAT, "qa_isolation":
       "the QA compose sets the limiter threshold out of the suite's reach (a high RATE_LIMIT value in the QA "
       "environment) so no test can exhaust it for another"}]}
GOOD = {"ticket": "ONODE-106", "shared_state": [{"what": WHAT, "qa_isolation":
        "the QA compose sets PASSES_GET_RATE_LIMIT_MAX high (1000000) so no test can exhaust it"}]}

print("== 1. the claim against the compose ==")
g = qi.gaps(BAD, COMPOSE, "docker-compose.qa.yml")
check("ONODE-106's 'a high RATE_LIMIT value' -> a gap naming RATE_LIMIT", len(g) == 1 and g[0].startswith("RATE_LIMIT"), g)
check("the variable the compose really sets -> no gap", qi.gaps(GOOD, COMPOSE) == [])
check("a claim with a value the compose sets -> no gap",
      qi.gaps({"shared_state": [{"what": "x", "qa_isolation": "PASSES_RATE_LIMIT_MAX=1000000"}]}, COMPOSE) == [])
check("prose naming no variable -> nothing to judge",
      qi.gaps({"shared_state": [{"what": "x", "qa_isolation": "each test owns its rows"}]}, COMPOSE) == [])
check("a bare MAX in prose is not a variable (ONODE-35)",
      qi.gaps({"shared_state": [{"what": "x", "qa_isolation": "the MAX=0 kill switch is off"}]}, COMPOSE) == [])
check("qa_env not set -> a gap; set to its value -> none",
      len(qi.gaps({"qa_env": {"RECONCILIATION_TOKEN": "qa-token"}}, COMPOSE)) == 1
      and qi.gaps({"qa_env": {"PASSES_RATE_LIMIT_MAX": "1000000"}}, COMPOSE) == [])
check("no compose text -> nothing refused", qi.gaps(BAD, "") == [])

print("\n== 1b. a name that explains a test is not a setting (OLY-60, ONODE-15) ==")
ONODE15 = ("QA compose sets PASSES_RATE_LIMIT_MAX=1000000 so no QA test can open the breaker; the breaker "
           "itself is proven by unit tests with a fake clock. QA proves only the timeout path (mock gateway "
           "slower than PAYMENT_GATEWAY_TIMEOUT_MS -> 502, no row).")
g = qi.gaps({"shared_state": [{"what": "breaker", "qa_isolation": ONODE15}]}, COMPOSE)
check("ONODE-15's 'slower than PAYMENT_GATEWAY_TIMEOUT_MS' is not a claim", g == [], g)
g = qi.gaps({"shared_state": [{"what": "x", "qa_isolation":
                               "The QA compose sets PASSES_RATE_LIMIT_MAX and RECONCILIATION_RATE_LIMIT_MAX high."}]}, COMPOSE)
check("'sets X and Y high' still claims both (Y unset -> one gap)", len(g) == 1 and g[0].startswith("RECONCILIATION"), g)
g = qi.gaps({"shared_state": [{"what": "x", "qa_isolation":
                               "PAYMENT_GATEWAY_TIMEOUT_MS is what the timeout test waits past; the compose raises nothing."}]}, COMPOSE)
check("a name BEFORE the verb is not what the sentence sets", g == [], g)

print("\n== 2. the save-time gate ==")
_orig = qi.compose_on_main
try:
    qi.compose_on_main = lambda key: (COMPOSE, "docker-compose.qa.yml")
    p = qi.problems(BAD)
    check("the gate refuses ONODE-106's claim and lists what the compose sets",
          len(p) == 1 and "PASSES_GET_RATE_LIMIT_MAX" in p[0] and "sets:" in p[0], p)
    check("…and passes the corrected claim", qi.problems(GOOD) == [])
    qi.compose_on_main = lambda key: (None, None)
    check("the compose cannot be read -> not refused (Hermes still checks at deploy)", qi.problems(BAD) == [])
finally:
    qi.compose_on_main = _orig
check("no ticket and no clone -> (None, None)", qi.compose_on_main("") == (None, None))

print("\n== 3. wired where it runs ==")
src = open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read()
check("Prometheus's save runs it through the project's policy",
      '_policy_gate("contract.qa_isolation_set", _iso_problems' in src)
hsrc = open(os.path.join(ROOT, "agents", "hermes", "agent.py"), encoding="utf-8").read()
check("Hermes's deploy check uses the same logic", "from core.qa_isolation import gaps" in hsrc)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
