# -*- coding: utf-8 -*-
"""No-LLM eval: a contract may not add a request field the card never declared.

SCRUM-5's card declared exactly five request fields and said the rate is fetched from the
exchange API. The contract came back with a sixth, `exchange_rate`, REQUIRED — the caller
would set the price it pays — plus two 400 rows defending it. Every structural gate passed
(the field had a type, a constraint, error rows, and the oracle consumed it), Themis approved
at gate 1, and a human had to notice. Athena and Artemis would then have written tests that
POST the field and the whole chain would have gone green on a hole in the pricing.

This eval calls the gate the agent loop actually calls — `_check_request_surface` — never a
copy of its rule, and it checks BOTH directions: the field that must be caught, and the
contracts that must be let through.

    python evals/test_request_surface_gate.py
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Prometheus"

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from agents.prometheus.agent import (  # noqa: E402
    _card_request_fields,
    _check_request_surface,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        failures.append(name)
        if detail:
            print("        " + str(detail)[:500])


# ── the real card text, verbatim from SCRUM-5's Jira description ──────────────────────────
# Kept as a fixture rather than fetched: an eval must run with no network, and the historical
# card text is what the gate was built against.
SCRUM5_CARD = (
    "Technical Design Specifications:\n\n"
    "API Endpoint: POST /api/v1/payments\n\n"
    "Request Body:\nJSON\n"
    '{\n  "order_id": "ORD-12345",\n  "fiat_amount": 1000.00,\n'
    '  "fiat_currency": "THB",\n  "token_symbol": "USDT",\n  "network": "POLYGON"\n}\n\n\n'
    "Response Body:\nJSON\n"
    '{\n  "payment_id": "PAY-UUID-789",\n  "wallet_address": "0x123...abc",\n'
    '  "crypto_amount": "28.500000",\n  "exchange_rate": "35.50",\n'
    '  "expires_at": "2023-10-27T10:15:00Z"\n}\n'
)

CARD_FIELDS = ["fiat_amount", "fiat_currency", "network", "order_id", "token_symbol"]

print("== reading the card's own request body ==")
got = _card_request_fields(SCRUM5_CARD)
check("SCRUM-5 card declares exactly its 5 fields", sorted(got) == CARD_FIELDS, sorted(got))
check("the RESPONSE body's fields are not mistaken for request fields",
      "payment_id" not in got and "expires_at" not in got, sorted(got))
# `exchange_rate` appears in the card — inside the RESPONSE body. The whole defect is that it
# is a response/derived value, so a gate that searched the card as flat text would pass it.
check("`exchange_rate` is in the card text but NOT a declared request field",
      "exchange_rate" in SCRUM5_CARD and "exchange_rate" not in got)

print("\n== must CATCH: the contract as Prometheus actually saved it ==")
BAD = {
    "ticket": "SCRUM-5",
    "request": {
        "order_id": "string, required", "fiat_amount": "number, required",
        "fiat_currency": "string, required", "token_symbol": "string, required",
        "network": "string, required",
        "exchange_rate": "number, required, > 0 — the locked rate supplied by the rate source",
    },
    "endpoints": [{"method": "POST", "path": "/api/v1/payments",
                   "request": {"order_id": "string", "exchange_rate": "number, required"}}],
}
problems = _check_request_surface(BAD, SCRUM5_CARD)
check("rejected", bool(problems), problems)
check("the rejection names the field", bool(problems) and "exchange_rate" in problems[0],
      problems)
check("the rejection names what the card did declare",
      bool(problems) and "order_id" in problems[0], problems)
check("the rejection says to amend the card, not just drop the field",
      bool(problems) and ("amend" in problems[0].lower()), problems)

print("\n== must CATCH: an extra field hiding in a SECOND endpoint only ==")
# The top-level `request` is the primary endpoint's body; a multi-endpoint contract carries
# the others inside their endpoint objects, so a gate reading only the top level is blind
# to exactly the place a widened surface is easiest to miss.
BAD2 = {
    "request": {k: "x" for k in CARD_FIELDS},
    "endpoints": [
        {"method": "POST", "path": "/api/v1/payments", "request": {k: "x" for k in CARD_FIELDS}},
        {"method": "POST", "path": "/api/v1/payments/confirm", "request": {"admin_override": "bool"}},
    ],
}
p2 = _check_request_surface(BAD2, SCRUM5_CARD)
check("rejected", bool(p2), p2)
check("names the nested field", bool(p2) and "admin_override" in p2[0], p2)

print("\n== must PASS: the corrected contract ==")
GOOD = {
    "request": {k: "x" for k in CARD_FIELDS},
    "endpoints": [{"method": "POST", "path": "/api/v1/payments",
                   "request": {k: "x" for k in CARD_FIELDS}}],
}
check("exactly the card's fields -> no complaint", _check_request_surface(GOOD, SCRUM5_CARD) == [])

FEWER = {"request": {"order_id": "x", "fiat_amount": "x"}, "endpoints": []}
# A contract may narrow (a split card legitimately delivers less of the body). Omission is
# _check_card_literals' job — the card quotes "fiat_currency", so that gate catches a drop.
# Two gates, two directions; this one must not double-report.
check("a NARROWER request is this gate's business to ignore",
      _check_request_surface(FEWER, SCRUM5_CARD) == [])

print("\n== must PASS: cards this gate does not apply to ==")
check("card with no request body at all -> no fields, no complaint",
      _card_request_fields("Just prose about a sweep job.") == set()
      and _check_request_surface(BAD, "Just prose about a sweep job.") == [])
check("GET-only card -> no complaint",
      _check_request_surface(BAD, "API Endpoint: GET /api/v1/users/{id}/loyalty") == [])
check("contract that is not a dict -> no crash, no complaint",
      _check_request_surface("not a contract", SCRUM5_CARD) == [])
check("empty description -> no complaint", _check_request_surface(BAD, "") == [])

print("\n== the card parser's robustness ==")
# A Jira ADF -> text conversion can mangle the block. Falling back to quoted keys keeps a
# WIDER card set, which can only make the gate quieter — never invent a rejection.
MANGLED = 'Request Body:\n{\n  "order_id": "ORD-1",\n  "fiat_amount": 1000,,\n}\n'
check("unparsable block still yields its keys",
      _card_request_fields(MANGLED) == {"order_id", "fiat_amount"},
      _card_request_fields(MANGLED))
check("...and a widened contract is still caught through the fallback",
      bool(_check_request_surface({"request": {"order_id": "x", "fiat_amount": "x",
                                               "exchange_rate": "x"}}, MANGLED)))
NESTED = 'Request Payload:\n{\n  "order_id": "O", "meta": {"source": "web"}\n}\n'
check('"Request Payload" heading is read too',
      "order_id" in _card_request_fields(NESTED), _card_request_fields(NESTED))
TWO = (SCRUM5_CARD + '\nRequest Body:\nJSON\n{\n  "payment_id": "P", "tx_hash": "0x1"\n}\n')
check("two request bodies in one card -> union of both",
      {"order_id", "tx_hash", "payment_id"} <= _card_request_fields(TWO),
      sorted(_card_request_fields(TWO)))

print("\n== the gate must be WIRED, not merely defined ==")
# A gate that exists but is never called is the failure mode that cost us HF_HUB_OFFLINE and
# ADD COLUMN IF NOT EXISTS: written correctly, evaluated at the wrong moment, and therefore
# reporting nothing while looking installed.
agent_src = io.open(os.path.join(ROOT, "agents", "prometheus", "agent.py"),
                    encoding="utf-8").read()
check("_check_request_surface is called somewhere besides its own def",
      agent_src.count("_check_request_surface") >= 2)
save_block = agent_src.split('if action == "save_design_contract" and res.get("success")')
check("...and the call sits in the save-SUCCESS branch", len(save_block) == 2
      and "_check_request_surface" in save_block[1][:1800], "not in the save-success branch")
check("the not-applicable case is printed, not silent",
      "request-surface gate" in agent_src and "not applicable" in agent_src)

print("\n== the shared contract parser serves both callers ==")
from agents.prometheus.agent import _parse_contract_arg  # noqa: E402

check("dict passes through", _parse_contract_arg({"a": 1}) == ({"a": 1}, None))
check("JSON string parses", _parse_contract_arg('{"a": 1}') == ({"a": 1}, None))
check("python-dict string parses via ast", _parse_contract_arg("{'a': 1}") == ({"a": 1}, None))
bad_parse, err = _parse_contract_arg("{not json at all")
check("garbage returns an error, not an exception", bad_parse is None and bool(err), err)
check("save_design_contract uses the shared parser (one parse, not two)",
      "contract, parse_error = _parse_contract_arg(content)" in agent_src
      and "contract = ast.literal_eval(content)" not in agent_src)

print()
if failures:
    print("❌ %d checks failed: %s" % (len(failures), failures))
    sys.exit(1)
print("✅ all checks passed")
