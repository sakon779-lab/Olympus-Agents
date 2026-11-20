# -*- coding: utf-8 -*-
"""A success worked_example carries the response BODY — only fields the body declares.

ONODE-12 round 5: the oracle put the HTTP code in `"status": 201`, so the body's own `status`
("ACTIVE") was renamed `"status_field"` — a field the API never returns. Themis gate 1, Athena and
gate 3 all passed it; Hermes's smoke caught it after the merge. Narrow by design: probed against
the 56 delivered contracts, a broad form flagged 8 legitimate ones (pages, multi-endpoint cards).
"""
import copy
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Prometheus"
from agents.prometheus.agent import _undeclared_example_fields, _validate_contract  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


GOOD = {
    "endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "object"}}],
    "success": {"status": 201, "body": {"id": "serial", "price": "computed", "currency": "THB",
                                        "status": "always \"ACTIVE\""}},
    "worked_examples": [
        {"input": {"months": 1}, "expected": {"price": 1500, "currency": "THB", "status": "ACTIVE"}},
        {"input": {"months": 0}, "expected": {"status": 400, "detail": "months must be 1-12"}},
    ],
}

print("== the body as declared passes ==")
check("declared fields only (error example skipped) -> clear", _undeclared_example_fields(GOOD) == [])

print("== ONODE-12 round 5 is refused ==")
bad = copy.deepcopy(GOOD)
bad["worked_examples"][0]["expected"] = {"status": 201, "price": 1500, "currency": "THB",
                                         "status_field": "ACTIVE"}
errs = _undeclared_example_fields(bad)
check("renamed body field + HTTP code in the body's status -> refused, naming both",
      len(errs) == 1 and "status_field" in errs[0] and "status=201" in errs[0], errs)
check("...and it is part of the save-time structure checks",
      any("status_field" in e for e in _validate_contract(bad)))

print("== where the declaration is not a plain field list, it stays quiet ==")
multi = copy.deepcopy(bad)
multi["endpoints"].append({"method": "GET", "path": "/passes/{id}"})
check("two endpoints (an example may describe the other one) -> skipped",
      _undeclared_example_fields(multi) == [])
page = copy.deepcopy(bad)
page["success"]["body"] = {"html_contains": ["ACTIVE"]}
check("a page body -> skipped", _undeclared_example_fields(page) == [])
prose = copy.deepcopy(bad)
prose["success"]["body"] = {"<unchanged>": "x", "X-Request-Id (header)": "y"}
check("not identifiers (PLRS-59 middleware) -> skipped", _undeclared_example_fields(prose) == [])

print("== a narrated card literal goes to `notes`, not business_rules (ONODE-12 B18-B20) ==")
from agents.prometheus.agent import _check_card_literals  # noqa: E402
from core.test_obligations import obligations  # noqa: E402

card = 'The replay saw the response body `{"txn_id":""}` and a 201.'
c = copy.deepcopy(GOOD)
c["business_rules"] = ["txn_id must be a non-empty string"]
msg = _check_card_literals(c, card)
check("a missing narrated literal is reported, and the advice names `notes`",
      len(msg) == 1 and "`notes`" in msg[0] and "obligation" in msg[0], msg)
c["notes"] = ['The card quotes `{"txn_id":""}` as the fraudulent response body - evidence only.']
check("...the same literal in `notes` satisfies the card gate", _check_card_literals(c, card) == [])
ids = [o.id for o in obligations(c)]
check("...and `notes` creates no test obligation", ids and not any("txn_id" in o.text and o.id.startswith("B") and "fraudulent" in o.text for o in obligations(c)), ids)

print("\n== a JSON body quoted INSIDE a string is not three literals ending in a backslash (ONODE-68, 16 Nov 2026) ==")
# Every fix card the blue team writes carries its replay evidence as an escaped body:
#   "body": "{\"error\":\"Bad Request\",\"message\":\"Client Error\",\"statusCode\":400}"
# The quote pattern read `error\`, `message\`, `statusCode\` — strings no contract can contain — and
# the designer was refused for them 21 times in a row, to max_steps.
import agents.prometheus.agent as _pa  # noqa: E402

card68 = ('Replay: `GET /nope` answers the framework body. Evidence step: {"status": 400, "body": '
          '"{\\"error\\":\\"Bad Request\\",\\"message\\":\\"Client Error\\",\\"statusCode\\":400}"}')
toks = sorted(set(_pa._card_literal_tokens(card68)))
check("the escaped quotes are quotes: the literals are the words, with no backslash",
      "error" in toks and "statusCode" in toks and not any(t.endswith("\\") for t in toks), toks)
c68 = copy.deepcopy(GOOD)
c68["notes"] = ["The card quotes the framework default body (keys error, message, statusCode, status, body; "
                "`Bad` Request / Client `Error`; `/nope`) as evidence only."]
msg68 = _check_card_literals(c68, card68)
check("…and a contract that names those words satisfies the gate", msg68 == [], msg68)
src_pa = open(_pa.__file__, encoding="utf-8").read()
sig, n = "", 0
for _ in range(4):
    sig, n = _pa._count_rejection("❌ REJECTED —  the same\n text", sig, n)
check("identical rejections are counted in a row (whitespace aside), a different one starts again",
      n == 4 and _pa._count_rejection("another", sig, n) == ("another", 1))
check("the card-literal rejection goes through the SAME counter as every other save rejection — it had none",
      src_pa.count("_count_rejection(") >= 4 and src_pa.count("raise Done(_stopped_on_rejection(") == 3
      and src_pa.index("card literals missing from the contract") < src_pa.rindex("raise Done(_stopped_on_rejection("))
check("…and the round is STOPPED at the sixth identical rejection instead of running to max_steps",
      _pa.MAX_IDENTICAL_REJECTIONS == 6 and _pa._stopped_on_rejection(6, "x").startswith("❌ BLOCKED")
      and "THE IDENTICAL PROBLEMS" in _pa._rejection_escalation(3))

print("\n== a reply CUT while typing a long value is named, not 'missing' (ONODE-72) ==")
cut = ('{"action": "save_design_contract", "args": {"filename": "ONODE-72.json"}}\n\n```json\n'
       '{"ticket": "ONODE-72", "worked_examples": [{"input": {"reason": "' + "ก" * 3000)
msg = _pa._cut_reply_message(cut)
check("a cut reply says CUT at the output limit, names the run, and says to write the length instead",
      "CUT at the output limit" in msg and "3000" in msg and "reason_length" in msg and "missing" not in msg, msg)
check("…a reply with no block at all still says the block is missing",
      "missing below the action" in _pa._cut_reply_message('{"action": "save_design_contract", "args": {}}'))
check("…the reply kept in history has the run folded (it would ride every later call)",
      len(_pa._shorten_runs(cut)) < 400, len(_pa._shorten_runs(cut)))
check("…and the cut-reply path goes through the one rejection counter (it stalled to max_steps, uncounted)",
      src_pa.index("missing = _cut_reply_message(content)") < src_pa.index("last_save_rejection, repeated_rejections = _count_rejection(\n                    missing"))
from core.parser import typed_long_value  # noqa: E402
check("typed_long_value finds the longest one-character run (40+), else None",
      typed_long_value("ab" + "x" * 50 + "y" * 45) == ("x", 50) and typed_long_value("x" * 39) is None)
src_at = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "athena",
                           "agent.py"), encoding="utf-8").read()
check("Athena's cut-reply message carries the same advice", "typed_long_value(content)" in src_at)

print("\n== state across requests must say how the parallel QA suite stays independent (ONODE-15) ==")
from agents.prometheus.agent import _check_shared_state  # noqa: E402
c = {"summary": "POST /passes: timeout + process-wide circuit breaker on the gateway",
     "business_rules": ["after 5 consecutive gateway failures the circuit breaker opens for 30s"]}
check("a circuit breaker with no shared_state → refused, naming it", bool(_check_shared_state(c)))
c["shared_state"] = [{"what": "the breaker", "qa_isolation": "QA compose sets the threshold to 1000000; unit tests prove it"}]
check("...with shared_state {what, qa_isolation} → accepted", _check_shared_state(c) == [])
c["shared_state"] = [{"what": "the breaker"}]
check("...an entry with no qa_isolation is still refused", bool(_check_shared_state(c)))
check("a card with no cross-request state is untouched",
      _check_shared_state({"summary": "quote a pass price", "business_rules": ["price = rate * months"]}) == [])

print("\n== an expression in the JSON block is named, and its refusal counts (ONODE-78, 20 Nov 2026) ==")
_bad = '{\n  "worked_examples": [\n    {"input": {"path": "/passes/" + "1".repeat(200), "id_length": 200}}\n  ]\n}'
_r = _pa.save_design_contract("ONODE-78.json", _bad)
check("the refusal names JSON's line and column and quotes the line, not an ast node",
      "line 3 column" in _r and '"1".repeat(200)' in _r and "ast." not in _r, _r)
check("…and says JSON has no expressions: give the length as its own field",
      "no expressions" in _r and '"id_length": 200' in _r, _r)
_s1, _ = _pa._count_rejection("x <ast.Constant object at 0x000001E1CD1F9D50>", "", 0)
_, _n = _pa._count_rejection("x <ast.Constant object at 0x000001E1CD1F9570>", _s1, 1)
check("two refusals that differ only by a memory address count as identical", _n == 2)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
