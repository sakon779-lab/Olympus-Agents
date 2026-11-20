# -*- coding: utf-8 -*-
"""A card that only MEASURES delivered endpoints has a path through the chain (20 Nov 2026).

Before: no acceptance id = "no QA work", so the deploy step ran the regression and k6 never ran, and
the developer was asked to implement a card with nothing to implement. Now
`perf_budget.is_measurement_card` decides: Athena and Hephaestus are skipped, Artemis runs (k6), and
his own missing CSV is expected. No LLM, no network, no git.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Themis"
from core import perf_budget as pb  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


EPS = [{"method": "POST", "path": "/passes/quote"}, {"method": "GET", "path": "/passes/{id}"}]
MEASURE = {"endpoints": EPS, "files_to_touch": [],
           "worked_examples": [{"input": {"vehicle": "car", "months": 1}, "expected": {"price": 1500}}] * 3,
           "test_layers": {"W1": "unit", "W2": "unit", "W3": "unit"},
           "performance": [{"endpoint": "POST /passes/quote", "vus": 10, "duration": "30s", "p95_ms": 300,
                            "max_error_rate": 0.01}]}

print("== 1. what a measure-only card is ==")
check("budgets, nothing to touch, every id at unit → measure-only", pb.is_measurement_card(MEASURE))
check("…not when it touches a file", not pb.is_measurement_card(dict(MEASURE, files_to_touch=["src/app.ts"])))
check("…not when it changes the schema",
      not pb.is_measurement_card(dict(MEASURE, schema_changes=["ALTER TABLE passes ADD COLUMN x int"])))
check("…not when an id is at acceptance (Athena has rows to write)",
      not pb.is_measurement_card(dict(MEASURE, test_layers={"W1": "acceptance", "W2": "unit", "W3": "unit"})))
check("…not without a budget", not pb.is_measurement_card(dict(MEASURE, performance=[])))
check("…not for no contract", not pb.is_measurement_card(None))

print("\n== 2. the chain routes it ==")
import a2a.choreography as ch  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
_orig = ac.get_design_contract
ac.get_design_contract = lambda key: MEASURE
try:
    check("Athena is skipped (no acceptance obligation)", ch._no_test_design("ONODE-99") is True)
    check("…but QA work remains: the deploy step goes to Artemis, not regression-only",
          ch._no_qa_work("ONODE-99") is False)
    check("the developer round is skipped", ch._measurement_only("ONODE-99") is True)
    ev = ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-99"}})
    check("design.approved → testcsv.approved(no_acceptance), no Athena round",
          ev and ev[0]["type"] == "testcsv.approved" and ev[0]["payload"].get("no_acceptance"), ev)
    calls = {}
    _dcb = ch._deliver_contract_branch
    ch._deliver_contract_branch = lambda key, kind="maintenance": calls.setdefault("kind", kind) and []
    import agents.hephaestus.agent as hp
    _run = hp.run_hephaestus_task
    hp.run_hephaestus_task = lambda *a, **k: calls.setdefault("hephaestus", True)
    try:
        ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-99"}})
    finally:
        ch._deliver_contract_branch, hp.run_hephaestus_task = _dcb, _run
    check("design.approved → the contract PR opened by the chain, no Hephaestus round",
          calls.get("kind") == "measurement" and "hephaestus" not in calls, calls)
    ac.get_design_contract = lambda key: dict(MEASURE, performance=[])
    check("a card with no budget and no acceptance id is still regression-only", ch._no_qa_work("ONODE-99") is True)
finally:
    ac.get_design_contract = _orig

print("\n== 3. Artemis's own missing CSV is expected ==")
import core.guard_hooks as gh  # noqa: E402
from core.agent_context import set_issue_key  # noqa: E402
from core.guard_runtime import GuardCtx, Rewrite  # noqa: E402
import core.tools.file_ops as fo  # noqa: E402
import core.tools.git_ops as go  # noqa: E402
_o = (ac.get_design_contract, fo.read_file, go.run_git_cmd)
ac.get_design_contract = lambda key: MEASURE
fo.read_file = lambda p: f"❌ File not found at {p}"
go.run_git_cmd = lambda *a, **k: ""
set_issue_key("ONODE-99")
try:
    r = gh.no_csv_after(GuardCtx("Artemis", "read_file", {"file_path": "test_designs/ONODE-99.csv"}, "playwright",
                                 {}, {}, {"success": False, "output": "❌ File not found at test_designs/ONODE-99.csv"}))
    check("reading its CSV → told it is a measure-only card and to write the k6 script, not BLOCKED",
          isinstance(r, Rewrite) and "measure-only" in r.output and "k6" in r.output, r)
finally:
    ac.get_design_contract, fo.read_file, go.run_git_cmd = _o
    set_issue_key(None)

print("\n== 3b. the deploy smoke does not send a measurement as a request (ONODE-76) ==")
settings.CURRENT_AGENT_NAME = "Hermes"
import agents.hermes.agent as he  # noqa: E402
ONODE76 = dict(MEASURE, worked_examples=[
    {"input": {"endpoint": "POST /passes/quote", "p95_ms": 210, "error_rate": 0.0, "budget_p95_ms": 300,
               "budget_error_rate": 0.01}, "expected": {"outcome": "PASSED", "exit_code": 0}}] * 3)
_o = ac.get_design_contract
ac.get_design_contract = lambda key: ONODE76
try:
    ok, rep = he._smoke_test("ONODE-76", {"url": "http://127.0.0.1:9"}, ".")
    check("a measure-only card's smoke is skipped with the reason, never POSTed (port 9 would refuse)",
          ok and "measure-only" in rep, rep)
finally:
    ac.get_design_contract = _o
settings.CURRENT_AGENT_NAME = "Themis"

print("\n== 4. the brief names the mock and the unmeasured setup ==")
b = pb.brief(MEASURE, "ONODE-99", "node_demo")
check("the brief says setup() requests count for no budget and names __ENV.MOCK_URL",
      "setup()" in b and "__ENV.MOCK_URL" in b, b)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
