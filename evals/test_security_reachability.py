# -*- coding: utf-8 -*-
"""Who can perform a finding's steps? A replay proves the effect, not that an attacker causes it.

SEC-ONODE-15-1: Ares armed the payment-gateway stub to answer 500 five times; the circuit breaker
opened and every user got 503. Recorded high, triaged high, fix card ONODE-20 — for a breaker doing
its job: no outside attacker controls the gateway. SEC-ONODE-8-1 (gateway SUCCESS with an empty
txn_id → a pass for free) also needs the stub — and IS real: it hands out value on a dependency's
word. The difference is machine-checkable: replay without the `arm` steps, and look at what the
finding shows (the service refusing work vs. something it should never have given).
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"
import core.security_probe as sp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


class FakeQA:
    """A QA target: POST /passes calls the 'gateway' (the armed stub, else a healthy SUCCESS)."""

    def __init__(self, breaker_threshold=5):
        self.stub, self.failures, self.rows, self.threshold = None, 0, [], breaker_threshold

    def arm(self, method, path, status, body):
        self.stub = (status, body or {})
        return f"armed {status}"

    def clear_stubs(self):
        self.stub = None

    def sql(self, q):
        plate = q.split("'")[1]
        return [{"count": sum(1 for r in self.rows if r["plate"] == plate and r["txn"] == "")}]

    def request(self, method, path, body, headers, repeat, count=False):
        if self.failures >= self.threshold:
            return [{"status": 503, "body": "payment gateway temporarily unavailable"}]
        status, gw = self.stub or (200, {"status": "SUCCESS", "txn_id": "txn_ok"})
        if status >= 500:
            self.failures += 1
            return [{"status": 502, "body": "payment gateway unavailable"}]
        self.rows.append({"plate": (body or {}).get("plate"), "txn": gw.get("txn_id")})
        return [{"status": 201, "body": {"txn_id": gw.get("txn_id")}}]


# deciding steps say which they are (16767f2, 8 Nov 2026): tripping the breaker is setup, the 503 /
# the stored row is the evidence — these samples predate that rule and failed on it until 14 Nov
BREAKER = ([{"arm": {"method": "POST", "path": "/charge", "status": 500, "body": {}}}]
           + [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "F{{run}}"}},
               "expect": {"status": 502}, "setup": True}] * 5
           + [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "L{{run}}"}},
               "expect": {"status": 503}, "evidence": True}])
TRUST = [{"arm": {"method": "POST", "path": "/charge", "status": 200, "body": {"status": "SUCCESS", "txn_id": ""}}},
         {"request": {"method": "POST", "path": "/passes", "body": {"plate": "Z{{run}}"}}, "expect": {"status": 201},
          "setup": True},
         {"sql": "SELECT count(*) FROM passes WHERE plate = 'Z{{run}}'", "expect": {"value": 1},
          "evidence": True}]
ATTACK = [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "A{{run}}"}}, "expect": {"status": 201}}]

print("== 1. who performs the steps ==")
label, why = sp.reachability(BREAKER, FakeQA())
check("the breaker 'DoS' needs the stubbed gateway failure → dependency_misbehaves", label == sp.DEPENDENCY, why)
check("...and what it shows is the service refusing work (503)", sp.proves_unavailability(BREAKER))
label, _ = sp.reachability(TRUST, FakeQA())
check("SEC-ONODE-8-1's shape also needs the stub → dependency_misbehaves", label == sp.DEPENDENCY)
check("...but it shows value handed out (201 + a row), not refusal", not sp.proves_unavailability(TRUST))
check("requests alone → attacker", sp.reachability(ATTACK, FakeQA())[0] == sp.ATTACKER)

print("\n== 2. Ares records only what it should ==")
import agents.ares.agent as ares  # noqa: E402
import core.finding_record as fr  # noqa: E402
from evals._finding_facts import FACTS, use_fake_repo  # noqa: E402
use_fake_repo(fr)
orig_session, orig_store, orig_load = ares._session, sp.store_finding, sp.load_findings
stored = []
fake = FakeQA()
fake.issue_key, fake.t = "X-1", {"base": "http://localhost:8006"}
ares._session = lambda: fake
sp.store_finding = lambda f: stored.append(f) or "stored"
sp.load_findings = lambda: list(stored)
try:
    out = ares.record_finding("breaker DoS", "high", "business_logic", "POST /passes", "503 for all", BREAKER, **FACTS)
    check("the breaker false positive is NOT recorded, with the reason", "NOT RECORDED" in out and "resilience" in out, out[:160])
    fake.__init__()
    out = ares.record_finding("free pass", "high", "payment_bypass", "POST /passes", "pass without charge", TRUST, **FACTS)
    check("the trust-boundary bug IS recorded, labelled dependency_misbehaves",
          "recorded" in out and stored and stored[-1]["precondition"] == sp.DEPENDENCY, out[:160])
finally:
    ares._session, sp.store_finding, sp.load_findings = orig_session, orig_store, orig_load

print("\n== 3. Aegis opens no card for a finding recorded before this check (SEC-ONODE-15-1) ==")
import agents.aegis.agent as aegis  # noqa: E402
legacy = {"id": "SEC-ONODE-15-1", "issue_key": "ONODE-15", "severity": "high", "steps": BREAKER}
orig_finding = aegis._finding
aegis._finding = lambda fid: legacy
try:
    out = aegis.open_fix_card("SEC-ONODE-15-1", "fix", "desc")
    check("open_fix_card refuses, and says why", out.startswith("[ERROR]") and "NO CARD" in out, out[:160])
finally:
    aegis._finding = orig_finding

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
