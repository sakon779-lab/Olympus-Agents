# -*- coding: utf-8 -*-
"""Hermes's deploy smoke sends a HAPPY example — never one the contract says must fail (3 Nov 2026).

ONODE-6 was a validation card: every worked example was an error written bare,
`{"input": {"vehicle": 123, …}, "expected": {"detail": "vehicle must be car or motorcycle"}}`.
The smoke took the first as its happy path, got the 400 the contract promised, and halted a
correct deploy — and the LLM diagnosis then blamed a docker service named 'api' that nobody had.

No network. Run: python evals/test_hermes_smoke_pick.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hermes"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


from agents.hermes.agent import _is_happy_example as happy  # noqa: E402

check("a bare {detail} is an error (ONODE-6)",
      not happy({"input": {"vehicle": 123}, "expected": {"detail": "vehicle must be car or motorcycle"}}))
check("{status: 400, detail} is an error", not happy({"expected": {"status": 400, "detail": "x"}}))
check("{status: 409, body: {detail}} is an error", not happy({"expected": {"status": 409, "body": {"detail": "x"}}}))
check("{body: {detail}} with no status is an error", not happy({"expected": {"body": {"detail": "x"}}}))
check("a success body is happy", happy({"expected": {"price": 8100, "currency": "THB"}}))
check("a business 'status' string is happy (PLRS-5)", happy({"expected": {"status": "SOFT_LOCKED"}}))
check("a success body that also carries a detail field is happy",
      happy({"expected": {"detail": "booked", "booking_id": 7}}))
check("null / empty expected is not a happy path", not happy({"expected": None}) and not happy({"expected": {}}))

print("\n== an example that states the request on the wire is sent that way (ONODE-61, 16 Nov 2026) ==")
# The card is about how a body is PARSED, so its example is the content type and the exact text.
# The smoke posted that dict itself as JSON; the healthy app said 400 "vehicle is required" and the
# deploy read as failed with the fix live on QA.
import agents.hermes.agent as ha  # noqa: E402

EX = {"content_type": "application/vnd.api+json",
      "raw_body": '{"vehicle": "car", "months": 3, "plate": "  AB1  "}', "gateway_status": "SUCCESS"}
wire = ha._raw_request({}, EX)
check("raw_body + content_type → that text, under that Content-Type",
      wire == (EX["raw_body"].encode("utf-8"), {"Content-Type": "application/vnd.api+json"}), wire)
check("…a raw_body with no content_type goes as application/json",
      ha._raw_request(None, {"raw_body": "{}"}) == (b"{}", {"Content-Type": "application/json"}))
check("an ordinary example (the body's own fields) is not a wire description",
      ha._raw_request({"vehicle": "car|motorcycle"}, {"vehicle": "car", "months": 3}) is None
      and ha._raw_request({}, None) is None)
check("an API whose request really has a `raw_body` field keeps it as a field",
      ha._raw_request({"raw_body": "string", "note": "string"}, {"raw_body": "x", "note": "y"}) is None)
src = open(os.path.join(ROOT, "agents", "hermes", "agent.py"), encoding="utf-8").read()
check("the smoke asks before it builds a JSON body",
      src.index("wire = _raw_request(request_shape, payload)") < src.index("body, body_unfilled = _smoke_body(request_shape, payload)"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
