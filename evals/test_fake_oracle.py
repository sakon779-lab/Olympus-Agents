# -*- coding: utf-8 -*-
"""Fake-oracle detector (core/rules_sandbox.lookup_table_oracle) — both directions.

It must catch a rules_code that LOOKS UP its answers keyed on the example inputs (PLRS-22's
per-plate table), and it must NOT refuse a rule that computes every branch and only spells out
what the contract itself obliges it to return (ONODE-12: refused 13 times for 402 / 502 / "THB" /
"ACTIVE", Prometheus ran out of steps and the card's DB backstop never got designed).
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.rules_sandbox import lookup_table_oracle

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


# --- ONODE-12 shape: a computed rule that branches on enums and returns mandated literals ---
COMPUTED = '''
def expected(payload):
    gw = payload.get("gateway_status")
    if gw != "SUCCESS":
        return {"status": 402, "body": {"detail": "payment declined"}}
    txn = payload.get("gateway_txn_id")
    if not isinstance(txn, str) or txn.strip() == "":
        return {"status": 502, "body": {"detail": "payment gateway unavailable"}}
    rate = 1500 if payload.get("vehicle") == "car" else 600
    price = rate * payload["months"]
    return {"vehicle": payload["vehicle"], "months": payload["months"], "price": price,
            "currency": "THB", "txn_id": txn, "status": "ACTIVE"}
'''


def onode12(rules_code=COMPUTED):
    def happy(txn):
        return {"input": {"vehicle": "car", "months": 1, "gateway_status": "SUCCESS",
                          "gateway_txn_id": txn},
                "expected": {"vehicle": "car", "months": 1, "price": 1500, "currency": "THB",
                             "txn_id": txn, "status": "ACTIVE"}}
    return {
        "ticket": "ONODE-12",
        "endpoints": [{"method": "POST", "path": "/passes", "success": {
            "status": 201,
            "body": 'object of {price: number, currency: "THB", status: "ACTIVE"}'}}],
        "success": {"fields": {"currency": 'always the literal string "THB"',
                               "status": 'always the literal string "ACTIVE"'}},
        "error_contract": [
            {"status": 402, "condition": "declined", "body": {"detail": "payment declined"}},
            {"status": 502, "condition": "gateway down",
             "body": {"detail": "payment gateway unavailable"}},
        ],
        "rules_code": rules_code,
        "worked_examples": [
            happy("txn_1"), happy(" txn_1 "),
            {"input": {"vehicle": "car", "months": 1, "gateway_status": "DECLINED"},
             "expected": {"status": 402, "body": {"detail": "payment declined"}}},
            {"input": {"vehicle": "car", "months": 1, "gateway_status": "SUCCESS",
                       "gateway_txn_id": ""},
             "expected": {"status": 502, "body": {"detail": "payment gateway unavailable"}}},
        ],
    }


print("== a computed rule is not a table (ONODE-12) ==")
check("enum branches + declared error codes + mandated literals -> not flagged",
      lookup_table_oracle(onode12()) is None)

c = onode12()
c["success"] = {}
c["endpoints"][0]["success"] = {"status": 201}
check("...without the spec mandating THB/ACTIVE those two still count as answers -> flagged",
      lookup_table_oracle(c) is not None)

print("== the declared success status is mandated too (ONODE-12 round 4) ==")
STATUS_CODE = COMPUTED.replace('return {"vehicle"', 'return {"http": 201, "vehicle"')
c = onode12(STATUS_CODE)
c["success"] = {}
for w in c["worked_examples"]:
    if "price" in w["expected"]:
        w["expected"]["http"] = 201
check("price 1500 + success status 201 declared on the endpoint -> not flagged",
      lookup_table_oracle(c) is None)
c["endpoints"][0]["success"] = {}
check("...the same oracle with no declared success status -> flagged (1500 + 201)",
      lookup_table_oracle(c) is not None)

print("== a mandated literal may have spaces (ONODE-16) ==")
REASON = ('def expected(payload):\n'
          '    out = []\n'
          '    for p in payload.get("passes", []):\n'
          '        if p.get("status") != "ACTIVE":\n'
          '            continue\n'
          '        if not str(p.get("txn_id", "")).strip():\n'
          '            out.append({"pass_id": p["id"], "reason": "blank txn_id"})\n'
          '        elif p.get("txn_id") not in [a["txn_id"] for a in payload.get("attempts", []) if a.get("outcome") == "SUCCESS"]:\n'
          '            out.append({"pass_id": p["id"], "reason": "no successful payment attempt"})\n'
          '    return {"suspicious": out}\n')
c16 = {"endpoints": [{"method": "GET", "path": "/passes/reconciliation", "success": {"status": 200,
        "body": 'object of {suspicious: list of {pass_id, reason: "blank txn_id" | "no successful payment attempt"}}'}}],
       "rules_code": REASON,
       "worked_examples": [{"input": {"passes": [{"id": 3, "status": "ACTIVE", "txn_id": " "},
                                                 {"id": 4, "status": "ACTIVE", "txn_id": "TXN-C"}],
                                      "attempts": [{"txn_id": "TXN-A", "outcome": "SUCCESS"}]},
                            "expected": {"suspicious": [{"pass_id": 3, "reason": "blank txn_id"},
                                                        {"pass_id": 4, "reason": "no successful payment attempt"}]}}]}
check("reasons quoted (with spaces) in the endpoint's success spec are mandated → not flagged",
      lookup_table_oracle(c16) is None)

print("== a bound is not a key (ONODE-29: `months > 12` with an example sending months=12) ==")
BOUND = '''
def expected(payload):
    months = payload.get("months")
    plate = payload.get("plate")
    existing = payload.get("existing")
    if not isinstance(months, int) or months < 1 or months > 12:
        return None
    if not isinstance(plate, str) or len(plate.strip()) > 10:
        return None
    if existing is None:
        return {"outcome": "new", "status": 201}
    if existing.get("months") == months and existing.get("plate") == plate.strip():
        return {"outcome": "idempotent", "status": 200}
    return {"outcome": "conflict", "status": 409, "detail": "txn_id already used for a different purchase"}
'''
c29 = {
    "ticket": "ONODE-29",
    "endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "pass"}}],
    "error_contract": [{"status": 409, "body": {"detail": "txn_id already used for a different purchase"}}],
    "rules_code": BOUND,
    "worked_examples": [
        {"input": {"months": 12, "plate": "A1", "existing": {"months": 1, "plate": "V1"}},
         "expected": {"outcome": "conflict", "status": 409, "detail": "txn_id already used for a different purchase"}},
        {"input": {"months": 1, "plate": " V1 ", "existing": {"months": 1, "plate": "V1"}},
         "expected": {"outcome": "idempotent", "status": 200}},
        {"input": {"months": 1, "plate": "V1", "existing": None}, "expected": {"outcome": "new", "status": 201}},
    ],
}
check("a validation bound equal to an example input is not a lookup key -> not flagged",
      lookup_table_oracle(c29) is None)
KEYED = BOUND.replace("if existing is None:", "if months == 12:\n        return {\"outcome\": \"conflict\", \"status\": 409, \"detail\": \"txn_id already used for a different purchase\"}\n    if existing is None:")
c29k = dict(c29, rules_code=KEYED)
check("...the same oracle branching on `months == 12` IS keyed on the example -> flagged",
      lookup_table_oracle(c29k) is not None and "12" in lookup_table_oracle(c29k)["keys"])
from core.rules_sandbox import _lookup_keys  # noqa: E402
check("keys: ==, in, dict key, subscript count; <, >, <=, >= do not",
      _lookup_keys({12, 7, 3, 9, 5}, "x == 12\ny in (7,)\nt = {3: 1}\nu = t[9]\nif z > 5: pass") == {12, 7, 3, 9})
check("unparsable source falls back to the textual test",
      _lookup_keys({12}, "def expected(payload): if months > 12") == {12})

print("== an allow-list is validation, not a key (the real ONODE-29 / ONODE-31 oracles) ==")
# Replaying every refused save on record through the detector (16 Nov 2026) left these two still
# refused: both compare the stored row with the request field by field, and the only "key" was
# `vehicle not in ("car", "motorcycle")`. ONODE-29's round sent twelve rewrites of its validation.
REAL29 = '''
def expected(payload):
    vehicle = payload.get("vehicle")
    months = payload.get("months")
    plate = payload.get("plate")
    price = payload.get("price")
    existing = payload.get("existing")
    if vehicle not in ("car", "motorcycle"):
        return None
    if not isinstance(months, int) or isinstance(months, bool) or months < 1 or months > 12:
        return None
    if not isinstance(plate, str) or plate.strip() == "" or len(plate.strip()) > 10:
        return None
    if existing is None:
        return {"outcome": "new", "status": 201}
    trimmed = plate.strip()
    mismatches = 0
    if existing.get("vehicle") != vehicle:
        mismatches += 1
    if existing.get("months") != months:
        mismatches += 1
    if existing.get("plate") != trimmed:
        mismatches += 1
    if existing.get("price") != price:
        mismatches += 1
    if mismatches == 0:
        return {"outcome": "idempotent", "status": 200}
    return {"outcome": "conflict", "status": 409, "detail": "txn_id already used for a different purchase"}
'''
_row = {"vehicle": "car", "months": 1, "plate": "V1", "price": 1200}
real29 = {
    "ticket": "ONODE-29",
    "endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "pass"}}],
    "error_contract": [{"status": 409, "body": {"detail": "txn_id already used for a different purchase"}}],
    "rules_code": REAL29,
    "worked_examples": [
        {"input": dict(_row, existing=dict(_row)), "expected": {"outcome": "idempotent", "status": 200}},
        {"input": dict(_row, vehicle="motorcycle", existing=dict(_row)),
         "expected": {"outcome": "conflict", "status": 409, "detail": "txn_id already used for a different purchase"}},
        {"input": dict(_row, months=12, existing=None), "expected": {"outcome": "new", "status": 201}},
    ],
}
check("ONODE-29's oracle, refused 12 times in one round, is not a lookup table",
      lookup_table_oracle(real29) is None)
REAL31 = '''
def expected(payload):
    stored = payload.get("stored")
    if stored is None:
        return None
    vehicle = payload.get("vehicle")
    if vehicle not in ("car", "motorcycle"):
        return None
    matches = stored.get("vehicle") == vehicle and stored.get("months") == payload.get("months")
    if matches:
        return {"status": 200, "outcome": "SUCCESS", "security_log": False}
    return {"status": 409, "outcome": "MISMATCH", "security_log": True}
'''
real31 = {
    "ticket": "ONODE-31", "rules_code": REAL31,
    "error_contract": [{"status": 409, "body": {"detail": "txn_id already used for a different purchase"}}],
    "worked_examples": [
        {"input": {"vehicle": "car", "months": 3, "stored": {"vehicle": "car", "months": 3}},
         "expected": {"status": 200, "outcome": "SUCCESS", "security_log": False}},
        {"input": {"vehicle": "motorcycle", "months": 3, "stored": {"vehicle": "car", "months": 3}},
         "expected": {"status": 409, "outcome": "MISMATCH", "security_log": True}},
    ],
}
check("…nor is ONODE-31's (stored row compared with the request)", lookup_table_oracle(real31) is None)
check("the exemption is the allow-list alone: `not in` two or more values, in a branch that only refuses",
      _lookup_keys({"car", "motorcycle"}, 'if v not in ("car", "motorcycle"):\n    return None') == set()
      and _lookup_keys({"car"}, 'if v not in ("car",):\n    return None') == {"car"}
      and _lookup_keys({"car", "motorcycle"}, 'if v in ("car", "motorcycle"):\n    return 1') == {"car", "motorcycle"}
      and _lookup_keys({"car", "motorcycle"}, 'if v not in ("car", "motorcycle"):\n    x = 1') == {"car", "motorcycle"})
check("…and a branch that RETURNS AN ANSWER under the same test is a key again",
      _lookup_keys({"car", "motorcycle"}, 'if v not in ("car", "motorcycle"):\n    return {"fee": 340}',
                   answers={340}) == {"car", "motorcycle"})
# ONODE-40 on the record: an allow-list AND one answer per action. Still a table.
ACTION = '''
def expected(payload):
    action = payload.get("action")
    if not payload.get("card") or action not in ("retire", "rewrite"):
        return None
    if action == "retire":
        return {"present_in_csv": False, "asserts_checked_type": "none", "asserts_suspicious_type": "none"}
    return {"present_in_csv": True, "asserts_checked_type": "number", "asserts_suspicious_type": "array"}
'''
action = {
    "ticket": "ONODE-40", "rules_code": ACTION,
    "worked_examples": [
        {"input": {"card": "ONODE-32", "action": "retire"},
         "expected": {"present_in_csv": False, "asserts_checked_type": "none", "asserts_suspicious_type": "none"}},
        {"input": {"card": "ONODE-32", "action": "rewrite"},
         "expected": {"present_in_csv": True, "asserts_checked_type": "number", "asserts_suspicious_type": "array"}},
    ],
}
hit40 = lookup_table_oracle(action)
check("a table behind an allow-list is still a table (ONODE-40: one fixed answer per action)",
      hit40 is not None and hit40["keys"] == ["retire"])
check("…and the verdict quotes the lines it rests on: where the key is tested, where the answers are spelled",
      hit40 is not None and hit40["key_lines"] == ['line 6: if action == "retire":']
      and any("line 8:" in ln and '"number"' in ln for ln in hit40["answer_lines"]))
prom_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "agents", "prometheus", "agent.py"), encoding="utf-8").read()
fake_part = prom_src.split('"Fake oracle",', 1)[1].split("schema_errors =", 1)[0]
check("Prometheus's refusal shows those lines and says validation is not what it is about",
      'fake.get("key_lines")' in fake_part and 'fake.get("answer_lines")' in fake_part
      and "change THOSE lines" in fake_part and "LABEL you made up" in fake_part)

print("== a lookup table is still caught (PLRS-22 shape) ==")
TABLE = '''
def expected(payload):
    if payload.get("plate") == "KK1234":
        return {"driver": "Somchai Jaidee", "fee": 340}
    if payload.get("plate") == "BB5678":
        return {"driver": "Malee Srisuk", "fee": 125}
    return None
'''
table = {
    "ticket": "PLRS-X",
    "endpoints": [{"method": "GET", "path": "/sessions/{plate}",
                   "success": {"status": 200, "body": "object of {driver: string, fee: number}"}}],
    "error_contract": [{"status": 404, "body": {"detail": "session not found"}}],
    "business_rules": ['the driver of plate "KK1234" is "Somchai Jaidee"'],
    "rules_code": TABLE,
    "worked_examples": [
        {"input": {"plate": "KK1234"}, "expected": {"driver": "Somchai Jaidee", "fee": 340}},
        {"input": {"plate": "BB5678"}, "expected": {"driver": "Malee Srisuk", "fee": 125}},
    ],
}
hit = lookup_table_oracle(table)
check("per-plate answer table -> flagged", hit is not None and "KK1234" in hit["keys"])
check("a value quoted in a business rule is NOT exempt (only the response spec mandates output)",
      hit is not None and "Somchai Jaidee" in hit["answers"])

print("\n== a column's CHECK vocabulary is the schema's word, not a looked-up answer (ONODE-94) ==")
from core.rules_sandbox import check_vocabulary  # noqa: E402
AUDIT = '''
def expected(payload):
    plate = payload.get("plate")
    if not isinstance(plate, str) or not plate.strip():
        return None
    row = {"reference": plate.strip(), "outcome": "SUCCESS"}
    if payload.get("gateway") == "declined":
        return {"status": 402, "body": {"detail": "payment declined"},
                "attempts": [{"reference": plate.strip(), "outcome": "DECLINED"}]}
    if payload.get("existing") == "different":
        return {"status": 409, "body": {"detail": "txn_id already used"},
                "attempts": [{"reference": plate.strip(), "outcome": "MISMATCH"}]}
    return {"status": 201, "body": {"plate": plate.strip()}, "attempts": [row]}
'''
audit = {
    "ticket": "ONODE-94",
    "endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "{plate}"}}],
    "error_contract": [{"status": 402, "body": {"detail": "payment declined"}},
                       {"status": 409, "body": {"detail": "txn_id already used"}}],
    "rules_code": AUDIT,
    "worked_examples": [
        {"input": {"plate": "AB1", "gateway": "success"},
         "expected": {"status": 201, "body": {"plate": "AB1"}, "attempts": [{"reference": "AB1", "outcome": "SUCCESS"}]}},
        {"input": {"plate": "CD2", "gateway": "declined"},
         "expected": {"status": 402, "body": {"detail": "payment declined"},
                      "attempts": [{"reference": "CD2", "outcome": "DECLINED"}]}},
        {"input": {"plate": "EF3", "gateway": "success", "existing": "different"},
         "expected": {"status": 409, "body": {"detail": "txn_id already used"},
                      "attempts": [{"reference": "EF3", "outcome": "MISMATCH"}]}},
    ],
}
DELIVERED = ["ALTER TABLE payment_attempts ADD CONSTRAINT payment_attempts_outcome_check "
             "CHECK (outcome IN ('SUCCESS','DECLINED','UNAVAILABLE','MISMATCH')) NOT VALID;"]
vocab = check_vocabulary(DELIVERED)
check("CHECK (outcome IN (...)) yields its four values",
      vocab == {"SUCCESS", "DECLINED", "UNAVAILABLE", "MISMATCH"})
check("without the schema the audit oracle reads as a table (what ONODE-94 met)",
      lookup_table_oracle(audit) is not None)
check("with the delivered schema's vocabulary it is not", lookup_table_oracle(audit, vocab) is None)
check("a CHECK in the contract's own schema_changes counts too",
      lookup_table_oracle({**audit, "schema_changes": DELIVERED}) is None)
check("a prose mention of the values in a business rule does NOT exempt them",
      lookup_table_oracle({**audit, "business_rules": ["outcome is 'SUCCESS','DECLINED' or 'MISMATCH'"]}) is not None)
check("the vocabulary of ANOTHER column does not exempt a real table",
      lookup_table_oracle(table, check_vocabulary(["CHECK (status IN ('ACTIVE','EXPIRED'))"])) is not None)
check("a bounds CHECK (no IN list) yields nothing", check_vocabulary(["CHECK (length(btrim(txn_id)) > 0)"]) == set())

print("\n== the banned-construct scan is ONE function, everywhere (ONODE-20) ==")
from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.athena.agent as ath  # noqa: E402
import agents.prometheus.agent as pro  # noqa: E402
RATE = ('def expected(payload):\n'
        '    if payload.get("attempts", 0) > 5:\n'
        '        return {"status": 429, "body": {"detail": "too many requests"}}\n'
        '    return {"ok": True}\n')
c = {"rules_code": RATE, "worked_examples": [
    {"input": {"attempts": 6}, "expected": {"status": 429, "body": {"detail": "too many requests"}}}]}
check("Prometheus: a 429 detail 'too many requests' is a string, not an import",
      not any("forbidden" in e for e in pro._check_worked_examples(c)))
check("Athena: the same rule passes her scan too", not any("forbidden" in e for e in ath._run_rules_check(RATE, [])))
check("...and a real `import requests` is still refused by both",
      any("forbidden" in e for e in pro._check_worked_examples({**c, "rules_code": "import requests\n" + RATE}))
      and any("forbidden" in e for e in ath._run_rules_check("import requests\n" + RATE, [])))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
