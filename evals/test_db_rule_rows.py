# -*- coding: utf-8 -*-
"""A database rule is proven by a refused direct write — Athena can design it, Artemis must name it.

ONODE-12 B10 (passes.txn_id may not be blank, a CHECK the deploy applies): the CSV had no honest way
to say "the database refuses this INSERT". Round 1 smuggled the words "JSON contains {...}" into
prose to get past the validator; round 2 Athena refused to cheat and blocked the whole CSV. The
form `SQL rejected by constraint '<name>'` is the honest one, tied to the contract's
schema_changes by name, and Artemis's spec must assert that name — a bare `.rejects.toThrow()`
passes on any typo.
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Athena"
import agents.athena.agent as ath  # noqa: E402
import agents.artemis.agent as art  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


NAME = "passes_txn_id_not_blank"
CONTRACT = {"schema_changes": [
    f"ALTER TABLE passes ADD CONSTRAINT {NAME} CHECK (length(btrim(txn_id)) > 0) NOT VALID;"]}


def row(steps, expected):
    return {"CaseID": "TC-014", "TestType": "Negative",
            "Description": "Verify the database refuses a pass with a blank txn_id",
            "PreRequisites": "None", "Steps": steps, "ExpectedResult": expected,
            "Post-Assertions": "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 0",
            "Teardown": "Execute SQL: DELETE FROM passes WHERE plate = 'P<dynamic_id>'",
            "Covers": "B10"}


INSERT = ("Execute SQL: INSERT INTO passes (vehicle, months, plate, price, currency, txn_id, status) "
          "VALUES ('car', 1, 'P<dynamic_id>', 1500, 'THB', '', 'ACTIVE')")
GOOD = row(INSERT, f"SQL rejected by constraint '{NAME}'")

print("== Athena: the form is accepted, and only in its honest shape ==")
errs = ath._validate_rows([GOOD])
check("a direct INSERT expecting the named constraint -> valid row", errs == [], errs)
errs = ath._validate_rows([row("Call POST /passes with JSON {'plate': 'P<dynamic_id>'}",
                               f"SQL rejected by constraint '{NAME}'")])
check("the form on an API call (no Execute SQL step) -> refused",
      any("Execute SQL" in e for e in errs), errs)
errs = ath._validate_rows([row(INSERT, "the INSERT fails on the CHECK constraint")])
check("prose with no form -> still refused, and the message names the new form",
      any("SQL rejected by constraint" in e for e in errs), errs)

SMUGGLED = row(INSERT, "SQL execution fails with a CHECK constraint violation on passes.txn_id; no "
                       "row is inserted. JSON contains {'detail': 'payment gateway unavailable'} is "
                       "NOT expected here — this is a direct DB insert, not an API call.")
errs = ath._validate_rows([SMUGGLED])
check("ONODE-12 TC-014 as delivered three rounds running (the words 'JSON contains' in prose) -> refused",
      any("direct 'Execute SQL' write" in e for e in errs), errs)

API_AFTER_SQL = row("Execute SQL: SELECT id FROM payment_methods WHERE user_id = '<dynamic_id>' LIMIT 1; "
                    "then Call POST /web/profile/payment-methods/{id}/set-default with form data {}",
                    "HTTP 200 OK. HTML contains ['Visa •••• 4242']")
check("PLRS-87 shape (a SELECT to find an id, THEN an API call) is an API row, not a DB-rule row",
      not any("direct 'Execute SQL' write" in e for e in ath._validate_rows([API_AFTER_SQL])))

print("== a stub must be on a path the project's contracts say the app calls (ONODE-15) ==")
orig_pct = ath._project_contract_text
ath._project_contract_text = lambda fn, c: ('POST /passes calls the payment gateway: POST '
                                            '{PAYMENT_GATEWAY_URL}/charge with JSON body')
mrow = lambda p: dict(GOOD, CaseID="TC-007", PreRequisites=f"Mock POST {p} to return HTTP 200 with JSON {{'status': 'SUCCESS'}}")
try:
    errs = ath._validate_mock_paths("ONODE-15.csv", [mrow("/external/payment/charge")], {"ticket": "ONODE-15"})
    check("ONODE-15's /external/payment/charge (a PLRS habit) → refused", len(errs) == 1 and "/external/payment/charge" in errs[0], errs)
    check("the declared /charge → accepted", ath._validate_mock_paths("ONODE-15.csv", [mrow("/charge")], {"ticket": "ONODE-15"}) == [])
    check("no card contract (SCRUM-30) → no judgement", ath._validate_mock_paths("SCRUM-30.csv", [mrow("/x")], None) == [])
    ath._project_contract_text = lambda fn, c: "no external call declared here"
    check("contracts that declare no {X_URL}/path → no judgement",
          ath._validate_mock_paths("X-1.csv", [mrow("/anything")], {"ticket": "X-1"}) == [])
finally:
    ath._project_contract_text = orig_pct

print("== Athena/Themis: the name must be one the contract declares ==")
check("declared constraint -> clear", ath._validate_constraint_rows([GOOD], CONTRACT) == [])
# 6 Nov 2026 (ONODE-23): a UNIQUE INDEX in schema_changes is a constraint the deploy applies
check("a unique index declared in schema_changes counts as a constraint",
      ath._validate_constraint_rows([row(INSERT, "SQL rejected by constraint 'passes_txn_id_unique'")],
                                    {"schema_changes": ["CREATE UNIQUE INDEX IF NOT EXISTS passes_txn_id_unique ON passes (txn_id)"]}) == [])
errs = ath._validate_constraint_rows([row(INSERT, "SQL rejected by constraint 'passes_txn_check'")],
                                     CONTRACT)
check("an invented name -> refused, listing what IS declared",
      len(errs) == 1 and NAME in errs[0], errs)
check("a contract with no constraint -> the row is refused",
      ath._validate_constraint_rows([GOOD], {"schema_changes": []}) != [])

# ONODE-60 (16 Nov 2026): the card keeps ONODE-23's UNIQUE index as its last line of defence and
# changes no schema itself. The deployed database carries every delivered card's schema_changes;
# the gate read only this card's and refused the row five saves running.
import core.contract_store as _cs  # noqa: E402

_real_delivered = _cs.delivered_contracts
_asked = []


def _fake_delivered(scope):
    _asked.append(scope)
    return [("ZZD-23", {"schema_changes": ["CREATE UNIQUE INDEX IF NOT EXISTS passes_txn_id_unique ON passes (txn_id)"]}, "main"),
            ("ZZD-12", {"schema_changes": [f"ALTER TABLE passes ADD CONSTRAINT {NAME} CHECK (length(btrim(txn_id)) > 0) NOT VALID;"]}, "main")]


_cs.delivered_contracts = _fake_delivered
try:
    UNIQ = row(INSERT, "SQL rejected by constraint 'passes_txn_id_unique'")
    card = {"ticket": "ZZD-60", "schema_changes": []}
    check("a constraint a DELIVERED card declared is on the deployed database -> clear",
          ath._validate_constraint_rows([UNIQ], card) == [] and _asked == ["ZZD"], (_asked,))
    errs = ath._validate_constraint_rows([row(INSERT, "SQL rejected by constraint 'passes_made_up'")], card)
    check("a name nobody declared is still refused, and the refusal lists the delivered ones too",
          len(errs) == 1 and "passes_made_up" in errs[0] and "passes_txn_id_unique" in errs[0]
          and "delivered" in errs[0], errs)
    _asked.clear()
    ath._validate_constraint_rows([GOOD], dict(CONTRACT, ticket="ZZD-12"))
    check("the delivered contracts are read only when a name is missing from the card's own", _asked == [], _asked)

    def _no_clone(scope):
        raise RuntimeError("no clone")
    _cs.delivered_contracts = _no_clone
    check("the project cannot be read -> the card's own declaration decides (refused, no crash)",
          len(ath._validate_constraint_rows([UNIQ], card)) == 1)
finally:
    _cs.delivered_contracts = _real_delivered

print("== Artemis: the spec must assert the rejection by name ==")
HEADER = "CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown,Covers\n"
CSV = HEADER + (f"TC-014,Negative,Verify the DB refuses a blank txn_id,None,\"{INSERT}\","
                f"SQL rejected by constraint '{NAME}',"
                "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 0,"
                "Execute SQL: DELETE FROM passes WHERE plate = 'P<dynamic_id>',B10\n")


def spec(assertion):
    return ('import { test, expect } from "../../resources/playwright/fixtures";\n'
            'test("TC-014 the database refuses a blank txn_id", async ({ db, dynamicId }) => {\n'
            '  try {\n'
            f'    {assertion}\n'
            "    expect(await db.value(`SELECT count(*) FROM passes WHERE plate = 'P${dynamicId}'`)).toBe(0);\n"
            '  } finally {\n'
            "    await db.exec(`DELETE FROM passes WHERE plate = 'P${dynamicId}'`);\n"
            '  }\n'
            '});\n')


with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "test_designs"))
    os.makedirs(os.path.join(ws, "tests", "x"))
    with open(os.path.join(ws, "test_designs", "X-1.csv"), "w", encoding="utf-8") as f:
        f.write(CSV)
    path = os.path.join(ws, "tests", "x", "X-1.spec.ts")
    insert = "await expect(db.exec(`INSERT INTO passes (txn_id, plate) VALUES ('', 'P${dynamicId}')`))"

    def problems(text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return art._check_spec_fidelity(path, ws)

    got = problems(spec(insert + f".rejects.toThrow(/{NAME}/);"))
    check("the spec asserts the named rejection -> faithful", got == [], got)
    got = problems(spec(insert + ".rejects.toThrow();"))
    check("a bare rejects.toThrow() -> named as unfaithful", any(NAME in p for p in got), got)

print("== OLY-55: a direct write the database ACCEPTS (ONODE-106: a trigger writes pass_registry) ==")
DEL = "Execute SQL: DELETE FROM passes WHERE id = <dynamic_id>"
POST = "Execute SQL: SELECT count(*) FROM pass_registry WHERE id = <dynamic_id> -> Expected: 0"


def acc(steps, expected, post=POST):
    return dict(row(steps, expected), TestType="Positive", **{"Post-Assertions": post, "Covers": "B20"})


errs = ath._validate_rows([acc(DEL, "SQL accepted")])
check("a direct DELETE expecting 'SQL accepted' with a read-back -> valid row", errs == [], errs)
errs = ath._validate_rows([acc(DEL, "SQL accepted", post="None")])
check("'SQL accepted' with nothing read back -> refused (proves nothing)",
      any("proves nothing" in e for e in errs), errs)
errs = ath._validate_rows([acc("Call DELETE /passes/<dynamic_id>", "SQL accepted")])
check("'SQL accepted' on an API call -> refused", any("Execute SQL" in e for e in errs), errs)
errs = ath._validate_rows([acc(DEL, "the trigger removes the registry row")])
check("prose on a direct write -> refused, and the message offers both database forms",
      any("SQL accepted" in e and "SQL rejected by constraint" in e for e in errs), errs)
ONODE106_TC017 = acc(DEL, "SQL rejected by constraint 'passes_quarantine_id_unique'")
check("ONODE-106 TC-017's shape (an accepted DELETE expected refused) still reads as a rejection row",
      ath._SQL_REJECTED_RE.search(ONODE106_TC017["ExpectedResult"]) is not None)
legacy = HEADER_LEGACY = ("CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown\n"
                          f"TC-001,Positive,d,None,\"{DEL}\",SQL accepted,\"{POST}\",None\n")
with tempfile.TemporaryDirectory() as _d:
    _p = os.path.join(_d, "X-1.csv")
    with open(_p, "w", encoding="utf-8") as f:
        f.write(legacy)
    _errs = ath._validate_csv(legacy)
check("the legacy CSV validator accepts the form too", not any("ExpectedResult missing" in e for e in _errs), _errs)

CSV2 = HEADER + (f"TC-017,Positive,Verify the trigger removes the registry row,None,\"{DEL}\","
                 f"SQL accepted,\"{POST}\",None,B20\n")


def spec2(body):
    return ('import { test, expect } from "../../resources/playwright/fixtures";\n'
            'test("TC-017 the trigger removes the registry row", async ({ db, dynamicId }) => {\n'
            f'  {body}\n'
            "  expect(await db.value(`SELECT count(*) FROM pass_registry WHERE id = ${dynamicId}`)).toBe(0);\n"
            '});\n')


with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "test_designs"))
    os.makedirs(os.path.join(ws, "tests", "x"))
    with open(os.path.join(ws, "test_designs", "X-1.csv"), "w", encoding="utf-8") as f:
        f.write(CSV2)
    path = os.path.join(ws, "tests", "x", "X-1.spec.ts")

    def problems2(text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(spec2(text))
        return art._check_spec_fidelity(path, ws)

    got = problems2("await db.exec(`DELETE FROM passes WHERE id = ${dynamicId}`);")
    check("Artemis: the write made and its effect read back -> faithful", got == [], got)
    got = problems2("await expect(db.exec(`DELETE FROM passes WHERE id = ${dynamicId}`)).rejects.toThrow();")
    check("Artemis: an accepted write asserted as refused -> named", any("ACCEPTS" in p for p in got), got)
    got = problems2("// nothing written")
    check("Artemis: the write never made -> named", any("never makes it" in p for p in got), got)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
