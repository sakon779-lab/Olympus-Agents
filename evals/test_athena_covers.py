# -*- coding: utf-8 -*-
"""Athena's CSV is the ACCEPTANCE layer, and every row says what it proves (3 Nov 2026).

ONODE-4: the developer's 43 unit tests cited every contract id; Athena's 28-row CSV then ran 19
negative rows for 6 errors over HTTP — the same matrix again — and nothing said which row proved
which rule. Now each row carries `Covers` (core/test_obligations ids) and save refuses:

  1. acceptance_review: uncited rows, unknown ids, unit-only rows, crowded errors, missing E/B
  2. a contract with no business rules still gets a happy path (W rows, capped)
  3. _validate_covers: the messages, advisory / off, no contract = nothing to judge, env-gated E exempt
  4. the column: optional in the row shape, written to the CSV, legacy 8-column CSV still valid,
     and tagging a delivered row with Covers is not an amendment
  5. Athena is handed the acceptance ids (and the unit ids to leave alone) up front
  6. a Post-Assertions query is keyed on <dynamic_id> — ONODE-8 counted 'AB1234' in parallel

No LLM, no network. Run: python evals/test_athena_covers.py
"""
import csv
import io
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Athena"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


import core.test_obligations as to  # noqa: E402

CONTRACT = {
    "ticket": "ONODE-4",
    "worked_examples": [
        {"input": {"vehicle": "car", "months_bought": 12, "months_used": 0}, "expected": {"refund": 14200}},
        {"input": {"vehicle": "car", "months_bought": 6, "months_used": 6}, "expected": {"refund": 0}},
    ],
    "error_contract": [
        {"condition": "vehicle missing", "status": 400, "body": {"detail": "vehicle is required"}},
        {"condition": "months_bought not an integer 1..12", "status": 400,
         "body": {"detail": "months_bought must be an integer from 1 to 12"}},
    ],
    "edge_cases": ["months_bought = 0, 13, 1.5", "months_used = 0 is valid"],
    "business_rules": ["refund = max(0, paid - used_value - 200)", "used months are charged at the full rate"],
}

print("== 1. acceptance_review ==")
check("covers_ids reads every form", to.covers_ids("E2") == ["E2"] and to.covers_ids("b1, w3") == ["B1", "W3"]
      and to.covers_ids("[E4][X8]") == ["E4", "X8"] and to.covers_ids("") == [])
good = {"TC-001": "B1, W1", "TC-002": "B2, W2", "TC-003": "E1", "TC-004": "E2", "TC-005": "E2"}
r = to.acceptance_review(CONTRACT, good)
check("a layered suite passes clean", not any(r.values()), r)
r = to.acceptance_review(CONTRACT, dict(good, **{"TC-006": "W1", "TC-007": "X1", "TC-008": "",
                                                "TC-009": "E2", "TC-010": "E9"}))
check("a W-only row is unit_only", ("TC-006", ["W1"]) in r["unit_only"], r["unit_only"])
check("an X-only row is unit_only", ("TC-007", ["X1"]) in r["unit_only"], r["unit_only"])
check("an empty Covers is uncited", r["uncited"] == ["TC-008"], r["uncited"])
check("a third row on E2 is crowded", r["crowded"] == [("E2", ["TC-004", "TC-005", "TC-009"])], r["crowded"])
check("an id the contract lacks is unknown", ("TC-010", ["E9"]) in r["unknown"], r["unknown"])
r = to.acceptance_review(CONTRACT, {"TC-001": "B1", "TC-002": "E1"})
check("B2 and E2 uncovered are missing", [o.id for o in r["missing"]] == ["E2", "B2"], r["missing"])
r = to.acceptance_review(dict(CONTRACT, test_layers={"W2": "both"}), {"TC-001": "W2", **good})
check("an id the contract moves to 'both' is an acceptance id", not r["unit_only"] and not r["missing"], r)

print("\n== 2. no business rules: a happy path may cite W alone (capped) ==")
no_b = {k: v for k, v in CONTRACT.items() if k != "business_rules"}
r = to.acceptance_review(no_b, {"TC-001": "W1", "TC-002": "W2", "TC-003": "E1", "TC-004": "E2"})
check("two W-only rows are the happy path", not r["unit_only"], r)
r = to.acceptance_review(no_b, {"TC-001": "W1", "TC-002": "W2", "TC-003": "W1", "TC-004": "E1", "TC-005": "E2"})
check("...the third is unit_only", r["unit_only"] == [("TC-003", ["W1"])], r["unit_only"])
check("an X row is never a happy path", to.acceptance_review(no_b, {"T": "X1", "E": "E1", "F": "E2"})["unit_only"])
# ONODE-35 r4 (8 Nov 2026): "B1, X11, W1, W2" — every id at unit — passed as a happy path for its W
r = to.acceptance_review(no_b, {"TC-001": "X1, W1", "TC-003": "E1", "TC-004": "E2"})
check("...nor is a row that cites W alongside a unit X (W ALONE is the allowance)",
      r["unit_only"] == [("TC-001", ["X1", "W1"])], r["unit_only"])
from core.artifact_diff import delta_errors as _de  # noqa: E402
_v = lambda rows: [f"[{c}] Covers only unit ids" for c in rows]  # noqa: E731
check("an error a DECLARED row (modifies.cases) still has is never excused as the delivered file's",
      _de(_v, ["TC-001", "TC-003"], ["TC-001", "TC-003"]) == []
      and _de(_v, ["TC-001", "TC-003"], ["TC-001", "TC-003"], always=["TC-001"]) == ["[TC-001] Covers only unit ids"])

print("\n== 3. _validate_covers ==")
import agents.athena.agent as aa  # noqa: E402

os.environ["OLYMPUS_COVERS"] = "enforce"   # pinned: never ask a real clone what the project declares
import core.artifact_diff as _ad  # noqa: E402
_no_clone = lambda ws, rel: ([], False)  # noqa: E731 — …nor what it has delivered: ONODE-4.csv is a
_ad.delivered_rows = _no_clone           # real file on the QA repo's main, and this eval reads no clone
try:
    rows = [{"CaseID": k, "Covers": v} for k, v in good.items()]
    check("a layered CSV saves", aa._validate_covers("ONODE-4.csv", rows, CONTRACT) == [])
    bad = rows + [{"CaseID": "TC-006", "Covers": "W1"}, {"CaseID": "TC-007", "Covers": "E2"},
                  {"CaseID": "TC-008"}]
    errs = aa._validate_covers("ONODE-4.csv", bad, CONTRACT)
    joined = "\n".join(errs)
    check("the unit-only row is refused, naming the layer", "[TC-006] Covers only ['W1']" in joined
          and "unit layer" in joined, joined)
    check("the crowded error is refused, naming its rows", "E2 is proven by 3 rows" in joined, joined)
    check("the uncited row is refused", "no `Covers`: TC-008" in joined, joined)
    # HOW A ROW LEAVES THE FILE (16 Nov 2026, ONODE-46): the refusal named TC-024, a DELIVERED row
    # Athena had not sent; "drop this row" meant leaving it out, which keeps it — four identical
    # refusals. The text now says which kind of row it is and the one way that kind leaves.
    RETIRE = '{"CaseID": "TC-006", "retire": true}'
    try:
        _ad.delivered_rows = lambda ws, rel: ([{"CaseID": "TC-006"}, {"CaseID": "TC-004"}], True)
        told = [e for e in aa._validate_covers("ONODE-4.csv", bad, CONTRACT)]
        unit = next(e for e in told if e.startswith("[TC-006]"))
        check("a DELIVERED unit-only row is told it is judged unsent, that leaving it out KEEPS it, and to retire it",
              "TC-006 is a DELIVERED row" in unit and "KEEPS it" in unit and RETIRE in unit
              and "re-aim it at an acceptance id" in unit and "BLOCKED: contract gap" in unit, unit)
        crowd = next(e for e in told if e.startswith("E2 is proven"))
        check("a crowded error says which of its rows are delivered, and that those leave only by retire",
              "TC-004 is already delivered" in crowd and '{"CaseID": "TC-004", "retire": true}' in crowd, crowd)
        check("…the same words for the delivered file and the new one, so an amendment is still judged by its delta",
              aa._validate_covers("ONODE-4.csv", bad, CONTRACT) == told)
        _ad.delivered_rows = lambda ws, rel: ([{"CaseID": "TC-001"}], True)
        unit = next(e for e in aa._validate_covers("ONODE-4.csv", bad, CONTRACT) if e.startswith("[TC-006]"))
        # ONODE-78 (20 Nov 2026): "leave it out" was true only without a refused draft — a smaller save
        # builds on the draft and keeps what it leaves out. retire is the ONE way, for every row.
        check("a row added this round is dropped with retire too — leaving it out keeps it",
              RETIRE in unit and "leaving it out KEEPS it" in unit and "leave it out of your next save" not in unit, unit)
        _ad.delivered_rows = lambda ws, rel: ([], False)
        unit = next(e for e in aa._validate_covers("ONODE-4.csv", bad, CONTRACT) if e.startswith("[TC-006]"))
        check("when no clone can say which it is, the same one way is named",
              RETIRE in unit and "leaving it out KEEPS it" in unit, unit)
        moved = dict(CONTRACT, test_layers={"B1": "unit"})
        unit = next(e for e in aa._validate_covers("ONODE-4.csv", [{"CaseID": "TC-024", "Covers": "B1, W1"}], moved)
                    if e.startswith("[TC-024]"))
        check("a business rule the contract moved to unit is said to be there by `test_layers`",
              "B1: at the unit layer in this contract, by `test_layers`" in unit, unit)
        import core.lessons as _L
        old_words = ("[TC-006] Covers only ['W1'] — the developer's unit layer, already proven id by id in the dev "
                     "repo. An acceptance row must prove an error (E) or a business rule (B) over the deployed "
                     "interface. Drop this row, or re-aim it")
        nov9_words = old_words + (" at an acceptance id its data really proves — this contract's are: E1, E2, B1. "
                                  "If the deployed service must show this behaviour")
        check("…and the rule keeps ONE signature in the lesson log across all three wordings (an apostrophe "
              "inside a word is not a quotation mark — it had split the rule's history since 9 Nov)",
              _L.signature(unit) == _L.signature(old_words) == _L.signature(nov9_words)
              and "developer's unit layer" in _L.signature(unit),
              (_L.signature(unit), _L.signature(nov9_words)))
        check("…while a real quotation still folds", _L.signature("Rejected: the value 'AB1' is not allowed here at all")
              == "Rejected: the value … is not allowed here at all")

        def _boom(ws, rel):
            raise RuntimeError("no clone")
        _ad.delivered_rows = _boom
        check("a clone that cannot be read changes the wording only, never the verdict",
              any(e.startswith("[TC-006] Covers only") for e in aa._validate_covers("ONODE-4.csv", bad, CONTRACT)))
    finally:
        _ad.delivered_rows = _no_clone
    errs = aa._validate_covers("ONODE-4.csv", [{"CaseID": "TC-001", "Covers": "B1"}], CONTRACT)
    check("missing acceptance ids are named with their text",
          any("[E1] vehicle missing" in e and "[B2]" in e for e in errs), errs)
    gated = dict(CONTRACT, error_contract=CONTRACT["error_contract"] + [
        {"condition": "SANDBOX_MODE=true", "status": 403, "body": {"detail": "sandbox only"}}])
    check("an env-gated error is not required",
          aa._validate_covers("ONODE-4.csv", rows, gated) == [], aa._validate_covers("ONODE-4.csv", rows, gated))
    check("no contract → nothing to judge", aa._validate_covers("ONODE-4.csv", bad, None) == [])
    os.environ["OLYMPUS_COVERS"] = "advisory"
    check("advisory: reported, not refused", aa._validate_covers("ONODE-4.csv", bad, CONTRACT) == [])
    os.environ["OLYMPUS_COVERS"] = "off"
    check("off: not judged", aa._validate_covers("ONODE-4.csv", bad, CONTRACT) == [])
finally:
    os.environ.pop("OLYMPUS_COVERS", None)

src = open(os.path.join(ROOT, "agents", "athena", "agent.py"), encoding="utf-8").read()
save = src.split("def save_test_design", 1)[1].split("\ndef ", 1)[0]
rowerr = src.split("def _row_errors", 1)[1].split("\ndef ", 1)[0]
check("save_test_design runs the gate (through _row_errors) before it writes",
      "_validate_covers(" in rowerr and "_row_errors(" in save and save.index("_row_errors(") < save.index("open(full_path"))

print("\n== 4. the column ==")
row = {"CaseID": "TC-001", "TestType": "Positive", "Description": "Verify refund", "PreRequisites": "Mock: None",
       "Steps": "Call POST /passes/refund-quote with JSON {'vehicle': 'car'}",
       "ExpectedResult": "HTTP 200 OK. JSON contains {'refund': 14200}", "Post-Assertions": "None",
       "Teardown": "None"}
check("a row without Covers is still a valid row shape", not any("Covers" in e for e in aa._validate_rows([row])),
      aa._validate_rows([row]))
out = list(csv.reader(io.StringIO(aa._rows_to_csv([dict(row, Covers="B1, W1")]))))
check("the CSV carries Covers as its last column", out[0][-1] == "Covers" and out[1][-1] == "B1, W1", out)
legacy = ("CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown\n"
          "TC-001,Positive,d,Mock: None,s,HTTP 200 OK. JSON contains {'a': 1},None,None")
check("a legacy 8-column CSV is still valid", aa._validate_csv(legacy) == [], aa._validate_csv(legacy))
from core.artifact_diff import diff_by_key, rows_by_case_id  # noqa: E402

d = diff_by_key(rows_by_case_id(aa._without_covers([row])),
                rows_by_case_id(aa._without_covers([dict(row, Covers="B1")])))
check("tagging a delivered row with Covers is not a modification", not d["modified"], d)

print("\n== 5. the brief ==")
b = to.brief(CONTRACT, "acceptance")
check("the acceptance brief lists E and B", "[E1]" in b and "[B2]" in b and "[W1]" not in b, b)
check("...names the unit ids to leave alone, and the Covers field",
      "W1, W2, X1, X2" in b and "`Covers`" in b, b)
orig = aa._load_contract
aa._load_contract = lambda key: CONTRACT if key == "ONODE-4" else None
try:
    first = aa._initial_state("Design test cases for ONODE-4", "covers_eval", 5)["history"][1]["content"]
    check("Athena's first message carries the acceptance ids", "[B1]" in first and "Covers" in first, first[-300:])
    first = aa._initial_state("Design test cases for ZZ-9", "covers_eval2", 5)["history"][1]["content"]
    check("...and a card with no contract gets no empty section", "Test obligations" not in first)
finally:
    aa._load_contract = orig
prompt = aa.SYSTEM_PROMPT
check("the prompt's field rule and example carry Covers",
      "COVERS RULE" in prompt and '"Covers": "B1, W2"' in prompt)

print("\n== 6. a DB check is scoped to this test (parallel-safe) ==")
shared = {"CaseID": "TC-004", "Post-Assertions":
          "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'AB1234' -> Expected: 0"}
own = {"CaseID": "TC-005", "Post-Assertions":
       "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 0"}
errs = aa._validate_parallel_safe([shared, own, {"CaseID": "TC-006", "Post-Assertions": "None"}])
check("a constant-keyed query is refused (ONODE-8 'AB1234')",
      len(errs) == 1 and errs[0].startswith("[TC-004]") and "plate = 'AB1234'" in errs[0], errs)
check("a <dynamic_id>-keyed query and a row with no DB check pass", not any("TC-005" in e or "TC-006" in e for e in errs))
two = {"CaseID": "TC-007", "Post-Assertions": "Execute SQL: SELECT count(*) FROM passes WHERE txn_id = "
       "'txn_<dynamic_id>' -> Expected: 1; Execute SQL: SELECT status FROM passes -> Expected: 'ACTIVE'"}
check("every query in the cell is judged, not just the first", len(aa._validate_parallel_safe([two])) == 1)
check("save_test_design runs it (through _row_errors)", "_validate_parallel_safe(" in rowerr)

print("\n== 7. one rule for which errors QA owns: coverage honours test_layers ==")
# ONODE-10: "E4": "unit" — Covers refused the row, the older coverage gate demanded it
moved = dict(CONTRACT, test_layers={"E2": "unit"})
owned = aa._acceptance_errors(moved, moved["error_contract"])
check("an error moved to the unit layer is not QA's to cover", [e["status"] for e in owned] == [400]
      and owned[0]["body"]["detail"] == "vehicle is required", owned)
rows_e1 = [{"CaseID": "TC-001", "TestType": "Negative", "Covers": "E1, B1",
            "ExpectedResult": "HTTP 400 Bad Request. JSON contains {'detail': 'vehicle is required'}"},
           {"CaseID": "TC-002", "Covers": "B2", "ExpectedResult": "HTTP 200 OK. JSON contains {'refund': 1}"}]
os.environ["OLYMPUS_COVERS"] = "enforce"
try:
    check("...so a CSV without E2 passes BOTH gates",
          aa._validate_error_coverage(rows_e1, owned) == [] and aa._validate_covers("ONODE-4.csv", rows_e1, moved) == [],
          (aa._validate_error_coverage(rows_e1, owned), aa._validate_covers("ONODE-4.csv", rows_e1, moved)))
finally:
    os.environ.pop("OLYMPUS_COVERS", None)
check("without test_layers every error is still QA's", len(aa._acceptance_errors(CONTRACT, CONTRACT["error_contract"])) == 2)
check("save_test_design uses it (through _row_errors)", "_acceptance_errors(contract, error_contract)" in rowerr)
tsrc = open(os.path.join(ROOT, "agents", "themis", "agent.py"), encoding="utf-8").read()
# ONODE-60 (16 Nov 2026): a 409 that only exists as the SECOND purchase. The row's expectation is
# two answers; read whole it was (201, the 409's detail) and the error had "NO test case at all".
_two_step = [{"CaseID": "TC-003", "TestType": "Negative",
              "ExpectedResult": ["HTTP 201 Created. JSON contains {'plate': 'W<dynamic_id>', 'status': 'ACTIVE'}",
                                 "HTTP 409 Conflict. JSON contains {'detail': 'txn_id already used for a different purchase'}"]}]
_e409 = [{"condition": "the trimmed txn_id already backs a different purchase", "status": 409,
          "body": {"detail": "txn_id already used for a different purchase"}}]
check("a multi-step row covers the error its LAST step answers (list form)",
      aa._validate_error_coverage(_two_step, _e409) == [], aa._validate_error_coverage(_two_step, _e409))
_piped = [dict(_two_step[0], ExpectedResult=" | ".join(_two_step[0]["ExpectedResult"]))]
check("…and in the delivered ' | ' form (ONODE-29's TC-002)", aa._validate_error_coverage(_piped, _e409) == [])
_wrong = [dict(_two_step[0], ExpectedResult="HTTP 201 Created. JSON contains {'status': 'ACTIVE'} | HTTP 200 OK. "
                                            "JSON contains {'detail': 'txn_id already used for a different purchase'}")]
check("…but a step with the right text under the wrong status covers nothing",
      len(aa._validate_error_coverage(_wrong, _e409)) == 1)

# ONODE-66 (16 Nov 2026): the card keeps a route's OWN 404 as it is (B5); the row proving that
# asserts ONODE-10's 'pass not found' — an error a DELIVERED card declares — and was refused as
# "NOT in the design contract's error_contract" while the Covers gate demanded a row for B5.
import core.contract_store as _cs66  # noqa: E402

_real_dc = _cs66.delivered_contracts
_cs66.delivered_contracts = lambda scope: [
    ("ZZE-10", {"error_contract": [{"condition": "no such pass", "status": 404, "body": {"detail": "pass not found"}}]}, "main")]
try:
    C66 = {"ticket": "ZZE-66", "error_contract": [{"condition": "no route matches", "status": 404, "body": {"detail": "Not Found"}}]}
    own = [{"CaseID": "TC-001", "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'Not Found'}"}]
    theirs = [{"CaseID": "TC-006", "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'pass not found'}"}]
    made_up = [{"CaseID": "TC-007", "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'nothing here'}"}]
    check("an error of the card's own contract is fine, as ever",
          aa._validate_error_contract(own, C66["error_contract"], C66) == [])
    check("an error a DELIVERED card declares, asserted verbatim, is not an invented one",
          aa._validate_error_contract(theirs, C66["error_contract"], C66) == [],
          aa._validate_error_contract(theirs, C66["error_contract"], C66))
    errs = aa._validate_error_contract(made_up, C66["error_contract"], C66)
    check("an invented detail is still refused, and the refusal lists the delivered ones too",
          len(errs) == 1 and "'nothing here'" in errs[0] and "pass not found" in errs[0], errs)
    check("without the contract (no project to ask) the card's own list decides, as before",
          len(aa._validate_error_contract(theirs, C66["error_contract"])) == 1)
    two = [{"CaseID": "TC-008", "ExpectedResult": "HTTP 201 Created. JSON contains {'status': 'ACTIVE'} | "
                                                  "HTTP 404 Not Found. JSON contains {'detail': 'made up'}"}]
    check("every step of a multi-step row is judged, not only the first",
          len(aa._validate_error_contract(two, C66["error_contract"], C66)) == 1)
finally:
    _cs66.delivered_contracts = _real_dc

check("Themis gate 2 runs the same rules (acceptance errors, Covers, parallel-safe)",
      "_acceptance_errors(contract" in tsrc and "_validate_covers(" in tsrc and "_validate_parallel_safe(" in tsrc)

print("== gate 2's advisor reads obligations by LAYER and rows with their Covers (16 Nov 2026) ==")
# Its skill predated test layers and its context was the contract's raw JSON cut at 4,000 chars:
# on six real (contract, CSV) pairs it raised 29 gaps, one of them true. With the layers and the
# Covers in front of it: the true one, plus one borderline, and nothing on the four right CSVs.
import agents.themis.agent as _th  # noqa: E402

CADV = {"ticket": "ZZE-66", "endpoints": [{"method": "GET", "path": "/nope"}],
        "worked_examples": [{"input": {"path": "/nope"}, "expected": {"status": 404}}],
        "edge_cases": ["GET /passes/abc/extra is unmatched too"],
        "error_contract": [{"condition": "no route matches", "status": 404, "body": {"detail": "Not Found"}}],
        "business_rules": ["a 404 a route handler produces itself keeps its own body " + "x" * 5000,
                           "the handler holds no state"],
        "test_layers": {"B2": "unit"}}
ROWS = [{"CaseID": "TC-001", "Covers": "E1", "Description": "unknown path", "Steps": "GET /nope",
         "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'Not Found'}"},
        {"CaseID": "TC-006", "Covers": "B1", "Description": "a route's own 404", "Steps": "GET /passes/999999999",
         "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'Not Found'}"}]
ctx = _th._test_review_context(CADV, ROWS, [])
check("the acceptance obligations are listed with their ids", "- [E1] " in ctx and "- [B1] " in ctx, ctx[:400])
check("…the unit-layer ids are named as NOT a gap (worked examples, edge cases, a rule moved to unit)",
      "UNIT-LAYER IDS" in ctx and "never a gap" in ctx
      and all(i in ctx.split("UNIT-LAYER IDS")[1].split("\n")[0] for i in ("W1", "X1", "B2")), ctx)
check("…and a unit-layer rule's text is not offered as something a row must prove", "holds no state" not in ctx)
check("every row carries the ids it cites, with its steps and expectation",
      "- TC-006 (Covers B1): a route's own 404" in ctx and "Steps: GET /passes/999999999" in ctx
      and "'detail': 'Not Found'" in ctx.split("TC-006")[1])
check("a long contract no longer pushes the rows out of what the advisor reads (it was cut at 4,000 chars)",
      len(ctx) < 3000 and "TEST CASES (2)" in ctx, len(ctx))
skill = _th._skill("30-test-review.md")
check("the advisor is asked for contradictions between a row and the obligation it cites — not coverage",
      "a row that says something the contract" in skill and "never a gap" in skill
      and "<CaseID> (Covers <id>)" in skill and "worked_example in the contract has no corresponding" not in skill)
check("gate 2 hands that context to the advisor", "_test_review_context(contract, checked_rows, cases)" in tsrc)
# measured on every delivered ONODE CSV (26 green suites, 385 rows): the only three flags were
# ONODE-12's TC-004/018/021 — rows LATER cards re-aimed (their modifies.cards), right by those cards
_real_amended = _th._amended_by_other_cards
_th._amended_by_other_cards = lambda key: {"TC-006"}
try:
    ctx2 = _th._test_review_context(CADV, ROWS, [])
finally:
    _th._amended_by_other_cards = _real_amended
check("a row a later card amended is not judged against this card's contract",
      "TC-006" not in ctx2 and "- TC-001 (Covers E1)" in ctx2, ctx2[-400:])

print("\n== a row she added leaves her refused draft by retire (ONODE-78, 20 Nov 2026) ==")
from core.agent_context import set_issue_key as _sik  # noqa: E402
_odr = _ad.delivered_rows
_ad.delivered_rows = lambda ws, rel: ([], False)          # a new card: nothing on origin/main
_sik("ONODE-78")
try:
    aa._DRAFTS.clear()
    aa._DRAFTS[aa._draft_key("ONODE-78.csv")] = [{"CaseID": f"TC-00{i}", "Covers": "E1"} for i in range(1, 9)]
    keep = [{"CaseID": f"TC-00{i}", "Covers": "E1", "Description": "fixed"} for i in range(1, 5)]
    merged, note = aa._merge_partial_amendment("ONODE-78.csv", keep)
    check("leaving rows out of a save onto a draft keeps them (the ONODE-50 rule stands)",
          [r["CaseID"] for r in merged] == [f"TC-00{i}" for i in range(1, 9)], merged)
    gone = keep + [{"CaseID": f"TC-00{i}", "retire": True} for i in range(5, 9)]
    merged, note = aa._merge_partial_amendment("ONODE-78.csv", gone)
    check("…and retiring them drops them from the draft — four rows left, the fixed ones",
          [r["CaseID"] for r in merged] == ["TC-001", "TC-002", "TC-003", "TC-004"]
          and all(r.get("Description") == "fixed" for r in merged), merged)
    check("…and the note says they were retired", "retired" in note, note)
    merged, _ = aa._merge_partial_amendment("ONODE-78.csv", [{"CaseID": "TC-008", "retire": True}])
    check("a save that only retires one draft row keeps the other seven",
          len(merged) == 7 and "TC-008" not in [r["CaseID"] for r in merged], merged)
finally:
    aa._DRAFTS.clear()
    _ad.delivered_rows = _odr
    _sik(None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
