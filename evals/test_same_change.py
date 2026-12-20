# -*- coding: utf-8 -*-
"""One response field changed everywhere is ONE behaviour, not the environment (20 Dec 2026, ONODE-88).

ONODE-88 masked the plate `GET /passes/{id}` answers. Ten delivered tests of six cards read a pass
back and expected the plate in clear; every failure was the same object diff. Six cards is past
OLYMPUS_RED_CARDS_MAX, so the red read as ENVIRONMENT RED — and ONODE-88 had no acceptance
obligation, so the deploy step ran the regression, said FAILED, and nothing followed: main red.

Now (a) a red whose every failing test differs in the SAME response field(s), each named in the
card's contract, carries a SAME CHANGE line and is not the environment; (b) the no-QA-work path
turns a red in other cards' suites into the same cross-card revision an Artemis round's RED
ELSEWHERE starts. A status diff (a limiter's 429) or a timeout stays the environment.
No LLM, no network, no git.
"""
import json
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Themis"
from core import amend_scope as am  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


E = "\x1b[2m"   # Playwright colours its diffs; the parser must see through them
R = "\x1b[22m"


def field_diff(field, want, got):
    return (f"Error: {E}expect({R}received{E}).{R}toMatchObject{E}({R}expected{E}){R}\n\n"
            f"\x1b[32m- Expected  - 1\x1b[39m\n\x1b[31m+ Received  + 1\x1b[39m\n\n"
            f"{E}  Object {{{R}\n\x1b[32m-   \"{field}\": \"{want}\",\x1b[39m\n"
            f"\x1b[31m+   \"{field}\": \"{got}\",\x1b[39m\n{E}    \"price\": 4500,{R}\n{E}  }}{R}")


STATUS_DIFF = "Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: 201\nReceived: 429"
TIMEOUT = "Test timeout of 30000ms exceeded."


def spec(file, title, msg):
    return {"file": file, "line": 10, "column": 7, "title": title,
            "tests": [{"status": "unexpected", "results": [{"status": "failed", "error": {"message": msg}}]}]}


def passing(file, title):
    return {"file": file, "line": 5, "column": 7, "title": title,
            "tests": [{"status": "expected", "results": [{"status": "passed"}]}]}


def report(specs):
    d = tempfile.mkdtemp(prefix="same_change_")
    os.makedirs(os.path.join(d, "results", "playwright"))
    with open(os.path.join(d, "results", "playwright", "node_demo.json"), "w", encoding="utf-8") as f:
        json.dump({"suites": [{"title": "", "suites": [{"title": s["file"], "specs": [s]} for s in specs]}]}, f)
    return d, os.path.join(d, "results", "playwright", "node_demo.json")


CONTRACT = {"endpoints": [{"method": "GET", "path": "/passes/{id}",
                           "success": {"status": 200, "body": "plate masked to ****<last two>"}}],
            "business_rules": ["GET /passes/{id} never answers the plate in clear"]}

PLATE = [spec(f"ONODE-{k}.spec.ts", f"TC-00{i} GET /passes/{{id}} reads the pass back",
              field_diff("plate", "ABC123", "****23"))
         for i, k in enumerate((8, 10, 12, 32, 58, 69), 1)] + [passing("ONODE-1.spec.ts", "TC-001 health")]

print("== 1. the diff is read through Playwright's colours ==")
ws, path = report(PLATE)
rows = am.failure_fields(path)
check("one row per FAILING test (the passing one is not there)", len(rows) == 6, rows)
check("each row's field is plate", all(f == frozenset({"plate"}) for _, f in rows), rows)

print("\n== 2. ONODE-88's shape: one field, six cards = one behaviour ==")
check("same_change names plate", am.same_change([path], CONTRACT) == ["plate"])
sec = am.failures_section(ws, 0, CONTRACT)
check("the section lists all six and carries SAME CHANGE",
      sec.count(".spec.ts:10:7") == 6 and am.has_same_change(sec), sec)
gate = "Repo gates: FAILED\n- node_demo: failed" + sec
reds = am.red_in_other_cards(gate, "ONODE-88", ())
check("red_in_other_cards names the six cards", len(reds) == 6, reds)
check("environment_red alone still calls it the environment (6 > 2 cards)",
      am.environment_red(reds, am.failing_count(gate)).startswith("ENVIRONMENT RED"))
check("no contract → no SAME CHANGE line (nothing to tie the field to)",
      not am.has_same_change(am.failures_section(ws, 0, None)))

print("\n== 3. what stays the environment ==")
_, p429 = report([spec(f"ONODE-{k}.spec.ts", "TC-001 buy", STATUS_DIFF) for k in (8, 10, 12, 29)])
check("a limiter's status diff (201 → 429) on every test is not a field change",
      am.same_change([p429], CONTRACT) == [])
_, pto = report([spec(f"ONODE-{k}.spec.ts", "TC-001 buy", TIMEOUT) for k in (8, 10, 12)])
check("timeouts are not a field change", am.same_change([pto], CONTRACT) == [])
_, pmix = report([spec("ONODE-8.spec.ts", "TC-001", field_diff("plate", "A", "****")),
                  spec("ONODE-10.spec.ts", "TC-002", field_diff("price", "4500", "0"))])
check("two different fields → not one behaviour", am.same_change([pmix], CONTRACT) == [])
_, pone = report([spec("ONODE-8.spec.ts", "TC-001", field_diff("plate", "A", "****")),
                  spec("ONODE-10.spec.ts", "TC-002", STATUS_DIFF)])
check("one field diff and one status diff → not one behaviour", am.same_change([pone], CONTRACT) == [])
check("a field the contract never names → not this card's change",
      am.same_change([path], {"endpoints": [{"method": "GET", "path": "/passes/{id}"}]}) == [])
check("a word that only CONTAINS the field does not count (licence_plate ≠ plate)",
      am.same_change([path], {"business_rules": ["licence_plate-number is stored"]}) == [])

print("\n== 4. the no-QA-work path turns it into ONE cross-card revision ==")
from a2a import choreography as ch  # noqa: E402
import core.ci as ci  # noqa: E402
orig = (ci.regression_now, ch._no_qa_work, dict(ch._CROSS_CARD_REVISIONS))
ch._no_qa_work = lambda key: True
try:
    ch._CROSS_CARD_REVISIONS.pop("ONODE-88", None)
    ci.regression_now = lambda key: gate
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-88"}})
    check("tests.failed + design.requested", [e["type"] for e in out] == ["tests.failed", "design.requested"], out)
    gap = out[1]["payload"]["gaps"][0] if len(out) > 1 else ""
    check("the revision names every red row and asks for modifies.cards",
          "modifies" in gap and "ONODE-32: TC-004" in gap and "ONODE-8: TC-001" in gap, gap)
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-88"}})
    check("a second red after the one revision → tests.failed only (a person decides)",
          [e["type"] for e in out] == ["tests.failed"], out)

    ch._CROSS_CARD_REVISIONS.pop("ONODE-77", None)
    ws429, _ = report([spec(f"ONODE-{k}.spec.ts", "TC-001 buy", STATUS_DIFF) for k in (8, 10, 12, 29)])
    ci.regression_now = lambda key: "Repo gates: FAILED\n- node_demo: failed" + am.failures_section(ws429, 0, CONTRACT)
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-77"}})
    check("a limiter's red across four cards → tests.failed naming ENVIRONMENT RED, no revision",
          [e["type"] for e in out] == ["tests.failed"] and "ENVIRONMENT RED" in out[0]["payload"]["summary"], out)

    ch._CROSS_CARD_REVISIONS.pop("ONODE-76", None)
    _ws2, _ = report([spec("ONODE-8.spec.ts", "TC-014 read back", STATUS_DIFF)])
    ci.regression_now = lambda key: "Repo gates: FAILED\n- node_demo: failed" + am.failures_section(_ws2, 0, CONTRACT)
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-76"}})
    check("one card red (under the threshold) → the revision, as an Artemis round would",
          [e["type"] for e in out] == ["tests.failed", "design.requested"], out)

    ci.regression_now = lambda key: "Repo gates: PASSED\n- node_demo: passed"
    check("green → tests.passed", [e["type"] for e in ch.on_deploy_done(
        {"payload": {"issue_key": "ONODE-75"}})] == ["tests.passed"])
finally:
    ci.regression_now, ch._no_qa_work = orig[0], orig[1]
    ch._CROSS_CARD_REVISIONS.clear()
    ch._CROSS_CARD_REVISIONS.update(orig[2])

print("\n== 5. the Artemis hook: SAME CHANGE clears the environment verdict ==")
import inspect  # noqa: E402
from core import guard_hooks  # noqa: E402
check("the tests-must-pass hook asks has_same_change before calling it the environment",
      "has_same_change(out)" in inspect.getsource(guard_hooks))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s)")
    sys.exit(1)
print("✅ all passed")
