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
print("\n== a card whose deliverable IS the not-found answer (ONODE-66, 16 Nov 2026) ==")
# ONODE-66 makes unknown routes answer 404 {"detail": "Not Found"}. Its contract's "endpoints" are
# requests that match no route, and the surface check read all four as unimplemented endpoints.
import core.tools.apollo_client as _apc  # noqa: E402


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.headers = status, body, {}

    def json(self):
        return self._body


class _Sess:
    def __init__(self, answers):
        self.answers = answers

    def request(self, method, url, **kw):
        return self.answers[(method, url.split("//", 1)[1].split("/", 1)[1])]


NF = _Resp(404, {"detail": "Not Found"})
C66 = {"ticket": "ZZS-66", "endpoints": [{"method": "GET", "path": "/nope"}, {"method": "DELETE", "path": "/passes/{id}"}],
       "success": {"status": 404, "body": {"detail": "Not Found"}}}
_orig_gdc, _orig_ms = _apc.get_design_contract, ha.make_session
try:
    ha.make_session = lambda: _Sess({("GET", "nope"): NF, ("DELETE", "passes/1"): NF, ("GET", "passes/1"): _Resp(200, {}),
                                     ("GET", "not-built"): NF, ("POST", "passes"): _Resp(400, {"detail": "vehicle is required"})})
    _apc.get_design_contract = lambda k: C66
    ok, report = ha._surface_check("ZZS-66", {"url": "http://localhost:8006"})
    check("the contract says these requests get 404 → a 404 is the deliverable, not a missing route",
          ok and "2 of them with the 404 the contract declares" in report, report)
    _apc.get_design_contract = lambda k: {"ticket": "ZZS-1", "endpoints": [{"method": "GET", "path": "/not-built"},
                                                                           {"method": "POST", "path": "/passes"}],
                                          "success": {"status": 201}}
    ok, report = ha._surface_check("ZZS-1", {"url": "http://localhost:8006"})
    check("an ordinary card's endpoint that answers the framework's not-found is still missing",
          not ok and "GET /not-built — 404, nothing routed there" in report and "POST /passes" not in report, report)
    _apc.get_design_contract = lambda k: {"ticket": "ZZS-2", "success": {"status": 200}, "endpoints": [
        {"method": "GET", "path": "/passes/{id}"}, {"method": "GET", "path": "/nope", "success": {"status": 404}}]}
    ok, report = ha._surface_check("ZZS-2", {"url": "http://localhost:8006"})
    check("the endpoint's own `success` decides before the contract's", ok and "1 of them with the 404" in report, report)
finally:
    _apc.get_design_contract, ha.make_session = _orig_gdc, _orig_ms

print("\n== a templated path takes the value the happy example names (ONODE-72) ==")
ex = {"input": {"id": "7", "plate": "กข 1234", "reason": "ขายรถแล้ว"}, "expected": {"id": 7, "status": "CANCELLED"}}
check("{id} ← the example's id (setup seeded pass 7; /passes/1/cancel got the promised 404)",
      ha._fill_path_params("/passes/{id}/cancel", ex) == "/passes/7/cancel")
check("…{pass_id} ← pass_id, else its last word id",
      ha._fill_path_params("/passes/{pass_id}", {"input": {"id": 3}}) == "/passes/3")
check("…no value, or a value that is not a plain path segment → 1, the seed convention",
      ha._fill_path_params("/lots/{id}", {"input": {"plate": "x"}}) == "/lots/1"
      and ha._fill_path_params("/lots/{id}", {"input": {"id": "a/b"}}) == "/lots/1"
      and ha._fill_path_params("/lots/{id}", None) == "/lots/1")

src = open(os.path.join(ROOT, "agents", "hermes", "agent.py"), encoding="utf-8").read()
check("the smoke asks before it builds a JSON body",
      src.index("wire = _raw_request(request_shape, payload)") < src.index("body, body_unfilled = _smoke_body(request_shape, payload)"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
