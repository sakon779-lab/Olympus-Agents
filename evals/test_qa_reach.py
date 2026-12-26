# -*- coding: utf-8 -*-
"""What QA is asked to prove is what QA can reach (24 Dec 2026, the user's choices after ONODE-94/95).

1. Inherited errors (choice A): an error a contract restates UNCHANGED from a delivered card that
   declares the same status + detail is neither this card's unit nor acceptance obligation.
2. Off-interface rules: a card whose endpoints are all non-HTTP (SCRIPT) may not leave a rule at
   acceptance that names no METHOD /path (contract.acceptance_on_qa via not_on_qa).
3. Rows reach the interface: a row expecting an HTTP answer must call an endpoint the project
   declares (artifact.rows_reach_the_interface).
4–10. Fixes from firing ONODE-94/95/96/97 (see each section).
11. A note carried forward may not cite a rule the revision re-words (revision.notes_follow_rules).
12. A multi-call row counts the table by its key alone (artifact.counts_see_every_call).
13. A card with no CSV of its own writes no spec of its own (tool.no_own_suite_without_rows).
No LLM, no git: delivered contracts are handed in or stubbed.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.test_obligations import (inherited_errors, obligations, brief, not_on_qa,  # noqa: E402
                                   off_interface, acceptance_review)

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    if not cond:
        FAILURES.append(name)


OWNER = {"ticket": "ZZQ-23", "error_contract": [
    {"status": 400, "condition": "vehicle absent", "body": {"detail": "vehicle is required"}},
    {"status": 402, "condition": "declined", "body": {"detail": "payment declined"}}]}
CARD = {"ticket": "ZZQ-94",
        "endpoints": [{"method": "POST", "path": "/passes"}],
        "error_contract": [
            {"status": 400, "condition": "vehicle absent (POST /passes) — UNCHANGED from ZZQ-23",
             "body": {"detail": "vehicle is required"}},
            {"status": 402, "condition": "declined — unchanged from ZZQ-23 but now also on a new path",
             "body": {"detail": "payment declined, retry later"}},
            {"status": 400, "condition": "vehicle absent, as ZZQ-23 says",
             "body": {"detail": "vehicle is required"}},
            {"status": 409, "condition": "UNCHANGED from ZZQ-77 (not delivered)", "body": {"detail": "conflict"}},
            {"status": 500, "condition": "new: the audit write fails", "body": {"detail": "internal error"}}],
        "business_rules": ["B1 the audit row is written before the DB calls (POST /passes)"],
        "test_layers": {"B1": "unit"}}

print("== 1. inherited errors (choice A) ==")
inh = inherited_errors(CARD, {"ZZQ-23": OWNER})
check("UNCHANGED + names a delivered card + same status and detail -> inherited", inh == {"E1": "ZZQ-23"}, inh)
check("a different detail, no 'unchanged' claim, or a card that is not delivered -> not inherited",
      all(k not in inh for k in ("E2", "E3", "E4")), inh)
check("a designer who sets the id's layer away from the default keeps it",
      inherited_errors({**CARD, "test_layers": {"E1": "acceptance"}}, {"ZZQ-23": OWNER}) == {})
check("writing the default 'both' out is not a request to prove it again (ONODE-94's revision)",
      inherited_errors({**CARD, "test_layers": {"E1": "both"}}, {"ZZQ-23": OWNER}) == {"E1": "ZZQ-23"})
_both = {o.id: o for o in obligations({**CARD, "test_layers": {"E1": "both"}, "inherited": {"E1": "ZZQ-23"}})}
check("…and obligations() agrees", not _both["E1"].acceptance and not _both["E1"].unit)
c = {**CARD, "inherited": inh}
obs = {o.id: o for o in obligations(c)}
check("an inherited error is neither unit nor acceptance", not obs["E1"].unit and not obs["E1"].acceptance)
check("the others keep their default layer", obs["E2"].acceptance and obs["E5"].unit)
text = brief(c, "acceptance")
check("the acceptance brief names it as proven by the owner and says not to copy rows",
      "E1 (ZZQ-23)" in text and "write NO row" in text and "[E1]" not in text, text)
check("the unit brief leaves it out", "[E1]" not in brief(c, "unit"))
rev = acceptance_review(c, {"TC-1": "E2", "TC-2": "E3", "TC-3": "E4", "TC-4": "E5"})
check("no row is demanded for an inherited error", all(o.id != "E1" for o in rev["missing"]), rev["missing"])

print("== 2. a card with no HTTP endpoint keeps no unreachable rule at acceptance ==")
SCRIPT = {"ticket": "ZZQ-95", "endpoints": [{"method": "SCRIPT", "path": "src/scripts/q.ts"}],
          "business_rules": ["B1 the script moves only blank rows", "B2 the cancel endpoint POST /passes/{id}/cancel is unchanged"]}
off = off_interface(SCRIPT)
check("a rule naming no METHOD /path -> off the interface", "B1" in off and "SCRIPT src/scripts/q.ts" in off["B1"], off)
check("a rule naming a delivered endpoint stays acceptance", "B2" not in off, off)
check("not_on_qa carries it, so the save gate refuses it AND a forced move is not a lost acceptance id",
      "B1" in not_on_qa(SCRIPT))
check("a card with an HTTP endpoint is untouched", off_interface({**SCRIPT, "endpoints": CARD["endpoints"]}) == {})
check("a test-maintenance card (modifies.cards) is untouched",
      off_interface({**SCRIPT, "modifies": {"cards": {"ZZQ-16": ["TC-015"]}}}) == {})
check("a card that declares no endpoints at all is not judged", off_interface({**SCRIPT, "endpoints": []}) == {})

print("== 3. a row reaches the interface ==")
from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Athena"
import agents.athena.agent as ath  # noqa: E402
import core.contract_store as cs  # noqa: E402
real = cs.delivered_contracts
cs.delivered_contracts = lambda scope, base_branch="main": [
    ("ZZQ-1", {"summary": "POST /fees/quote (ZZQ-1) is untouched", "endpoints": []}, None),
    ("ZZQ-72", {"endpoints": [{"method": "POST", "path": "/passes/{id}/cancel"}]}, None)]
try:
    rows = [
        {"CaseID": "TC-001", "Steps": "Call POST /passes with JSON {}", "ExpectedResult": "HTTP 400 Bad Request. JSON contains {}"},
        {"CaseID": "TC-002", "Steps": "Call POST /passes/<dynamic_id>/cancel", "ExpectedResult": "HTTP 200 OK. JSON contains {}"},
        {"CaseID": "TC-003", "Steps": "Call POST /fees/quote with JSON {}", "ExpectedResult": "HTTP 200 OK. JSON contains {}"},
        {"CaseID": "TC-004", "Steps": "Run the quarantine script with the apply flag", "ExpectedResult": "HTTP 200 OK. JSON contains {'moved': 1}"},
        {"CaseID": "TC-005", "Steps": "Call POST /scripts/quarantine", "ExpectedResult": "HTTP 200 OK. JSON contains {}"},
        {"CaseID": "TC-006", "Steps": "Call GET /nope", "ExpectedResult": "HTTP 404 Not Found. JSON contains {'detail': 'Not Found'}"},
        {"CaseID": "TC-007", "Steps": "Execute SQL INSERT …", "ExpectedResult": "SQL rejected by constraint 'x'"},
    ]
    errs = ath._validate_row_endpoints(rows, {"ticket": "ZZQ-95", "endpoints": CARD["endpoints"]})
    joined = " | ".join(errs)
    check("declared, delivered, and text-named routes pass; a 404 probe of an unknown path passes; SQL rows are not judged",
          not any(f"[TC-00{n}]" in joined for n in (1, 2, 3, 6, 7)), errs)
    check("a row expecting HTTP with no call -> refused, with the BLOCKED: contract gap way out",
          "[TC-004]" in joined and "contract gap" in joined, errs)
    check("a row calling an invented route -> refused", "[TC-005]" in joined and "POST /scripts/quarantine" in joined, errs)
    check("nothing declared anywhere -> fail-open",
          (lambda: (setattr(cs, "delivered_contracts", lambda *a, **k: []),
                    ath._validate_row_endpoints(rows, {"ticket": "ZZQ-95", "endpoints": []}) == [])[1])())
finally:
    cs.delivered_contracts = real
check("the check runs inside every save (_row_errors)", "_validate_row_endpoints(rows, contract)" in
      open(ath.__file__, encoding="utf-8").read())

print("== 4. another card's row is declared in modifies.cards, not modifies.cases (ONODE-96) ==")
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pro  # noqa: E402
real_csvs, real_del = pro._delivered_csvs, pro._delivered
pro._delivered_csvs = lambda: {"ZZQ-16": [{"CaseID": "TC-015"}], "ZZQ-29": [{"CaseID": "TC-001"}]}
pro._delivered = lambda k: {"ZZQ-16": {}, "ZZQ-29": {}}
try:
    first = {"ticket": "ZZQ-96", "summary": "Fix ZZQ-16 TC-015 so it proves B11", "modifies": {"cases": ["TC-015"]}}
    out = pro._own_cases_exist(first)
    check("a first design naming 'own' rows while it has no CSV -> refused, pointing at modifies.cards and the card it names",
          out and "modifies.cards" not in out[0].split("goes in")[0] and '"cards"' in out[0] and "ZZQ-16" in out[0], out)
    check("modifies.cards instead -> fine", pro._own_cases_exist({**first, "modifies": {"cards": {"ZZQ-16": ["TC-015"]}}}) == [])
    check("a card with its own CSV on main (or already delivered) is not judged — retired rows stay declared",
          pro._own_cases_exist({**first, "ticket": "ZZQ-29", "modifies": {"cases": ["TC-099"]}}) == [])
    check("the check runs in the contract structure gate", "errors += _own_cases_exist(contract)" in
          open(pro.__file__, encoding="utf-8").read())
finally:
    pro._delivered_csvs, pro._delivered = real_csvs, real_del

print("== 5. gate 3 judges a test-maintenance card's contract PR by machine (ONODE-96) ==")
settings.CURRENT_AGENT_NAME = "Themis"
import agents.themis.agent as them  # noqa: E402
MAINT = {"ticket": "ZZQ-96", "modifies": {"cards": {"ZZQ-16": ["TC-015"]}},
         "endpoints": [{"method": "SCRIPT", "path": "test_designs/ZZQ-16.csv"}]}
real_gdc = them.get_design_contract
them.get_design_contract = lambda k: MAINT
try:
    def diff(*files):
        return "".join(f"diff --git a/{f} b/{f}\n+x\n" for f in files)
    ok = them.review_code("ZZQ-96", diff(".olympus/contracts/ZZQ-96.json", ".olympus/contracts/ZZQ-96.md"))
    check("contract files only -> APPROVE without asking for QA files in the app diff",
          ok.get("verdict") == "APPROVE" and "maintenance" in ok.get("summary", ""), ok)
    ok2 = them.review_code("ZZQ-96", diff(".olympus/contracts/ZZQ-96.json", "tests/zzq-96.test.ts"))
    check("contract + a test file -> APPROVE (no application file)", ok2.get("verdict") == "APPROVE", ok2)
    bad = them.review_code("ZZQ-96", diff(".olympus/contracts/ZZQ-96.json", "src/routes/passes.ts"))
    check("an application file -> REJECT, named", bad.get("verdict") == "REJECT"
          and "src/routes/passes.ts" in " ".join(bad.get("gaps") or []), bad)
finally:
    them.get_design_contract = real_gdc

print("== 6. a maintenance card is known by what it touches, not only by SCRIPT endpoints (ONODE-97) ==")
from core.amend_scope import is_maintenance_card  # noqa: E402
M97 = {"ticket": "ZZQ-97", "modifies": {"cards": {"ZZQ-12": ["TC-004"]}},
       "endpoints": [{"method": "GET", "path": "/passes/{id}"}],
       "files_to_touch": ["test_designs/ZZQ-12.csv — TC-004 only", "tests/node_demo/ZZQ-12.spec.ts — TC-004 body"],
       "business_rules": ["B1 the row expects the masked plate"], "test_layers": {"B1": "unit"}}
check("HTTP endpoints the rows call + only test files to touch + no acceptance id -> maintenance", is_maintenance_card(M97))
check("a source file to touch -> a code card", not is_maintenance_card({**M97, "files_to_touch": M97["files_to_touch"] + ["src/routes/passes.ts"]}))
check("an acceptance id of its own -> a code card", not is_maintenance_card({**M97, "test_layers": {}}))
check("no files_to_touch -> not judged maintenance by this path", not is_maintenance_card({**M97, "files_to_touch": []}))

print("== 7. ONODE-94's revision: inherited ids are not acceptance taken away; a default answer is named ==")
real_gdc2, real_del2 = pro.__dict__.get("_delivered"), None
import core.tools.apollo_client as ac  # noqa: E402
real_get = ac.get_design_contract
PUB = {**CARD, "test_layers": {"B1": "unit", "E2": "unit", "E3": "unit", "E4": "unit", "E5": "unit"}}
ac.get_design_contract = lambda k: PUB
pro._delivered = lambda k: {"ZZQ-23": OWNER}
try:
    check("every published acceptance id inherited -> the revision is not refused for emptying acceptance",
          pro._check_acceptance_kept(PUB) == [], pro._check_acceptance_kept(PUB))
finally:
    ac.get_design_contract, pro._delivered = real_get, real_gdc2
hint = pro._default_hint({"answer_lines": ['    plate = payload.get("plate", "AB1")']})
check("an answer held in a .get() default -> the refusal names the key to put in the examples",
      "`plate`" in hint and "EVERY worked example" in hint, hint)
check("no default -> no extra hint", pro._default_hint({"answer_lines": ['    return {"price": 500}']}) == "")

print("== 8. a card with no rows of its own is told so (ONODE-94 r6) ==")
from core.amend_scope import brief as amend_brief  # noqa: E402
NOROWS = {**CARD, "inherited": {"E1": "ZZQ-23"},
          "test_layers": {"E2": "unit", "E3": "unit", "E4": "unit", "E5": "unit", "B1": "unit"},
          "modifies": {"cards": {"ZZQ-60": ["TC-022"]}}}
b = brief(NOROWS, "acceptance")
check("the acceptance brief says NONE of its own, names the owners, and says write no CSV",
      "NONE of this card's own" in b and "ZZQ-23" in b and "Write NO CSV" in b, b)
a = amend_brief(NOROWS, "ZZQ-94", "design")
check("the amend brief does not say 'save your own CSV as usual' to such a card",
      "as usual" not in a and "NO rows of its own" in a and "test_designs/ZZQ-60.csv: TC-022" in a, a)
check("a card with rows of its own still hears 'as usual'",
      "as usual" in amend_brief({**CARD, "modifies": {"cards": {"ZZQ-60": ["TC-022"]}}}, "ZZQ-94", "design"))

print("== 9. Artemis: a code card with no rows of its own does not trip the NO-CSV stop (ONODE-94 r7) ==")
import core.guard_hooks as gh  # noqa: E402
from core.agent_context import set_issue_key  # noqa: E402
from core.guard_runtime import GuardCtx, Rewrite  # noqa: E402
import core.tools.file_ops as fo  # noqa: E402
import core.tools.git_ops as go  # noqa: E402
_o = (ac.get_design_contract, fo.read_file, go.run_git_cmd)
fo.read_file = lambda p: f"❌ File not found at {p}"
go.run_git_cmd = lambda *a, **k: ""
set_issue_key("ZZQ-94")
try:
    def read_own():
        return gh.no_csv_after(GuardCtx("Artemis", "read_file", {"file_path": "test_designs/ZZQ-94.csv"}, "playwright",
                                        {}, {}, {"success": False, "output": "❌ File not found at test_designs/ZZQ-94.csv"}))
    ac.get_design_contract = lambda key: NOROWS
    r = read_own()
    check("no own rows + modifies.cards -> told its work is the amended rows, not BLOCKED",
          isinstance(r, Rewrite) and "none is expected" in r.output and "ZZQ-60: TC-022" in r.output, r)
    ac.get_design_contract = lambda key: {**CARD, "modifies": {"cards": {"ZZQ-60": ["TC-022"]}}}
    r = read_own()
    check("a card WITH rows of its own and a missing CSV is still stopped",
          isinstance(r, Rewrite) and "NOT FOUND" in r.output, r)
finally:
    ac.get_design_contract, fo.read_file, go.run_git_cmd = _o
    set_issue_key(None)

print("== 10. a forced move judged on the PUBLISHED contract (ONODE-95 r4) ==")
PUB95 = {**SCRIPT, "business_rules": ["B1 the script moves only blank rows", "B2 the script logs what it moved",
                                      "B3 the script is idempotent", "B4 GET /passes/reconciliation is unchanged"]}
REV95 = {**PUB95, "test_layers": {"B1": "unit", "B2": "unit", "B3": "unit"}}
ac.get_design_contract = lambda k: PUB95
pro._delivered = lambda k: {}
try:
    check("moving 3 of 4 rules the SCRIPT card cannot show over HTTP is not 'more than half moved'",
          pro._check_acceptance_kept(REV95) == [], pro._check_acceptance_kept(REV95))
    check("…while a move of a rule that names an endpoint still counts",
          pro._check_acceptance_kept({**REV95, "test_layers": {**REV95["test_layers"], "B4": "unit"}}) != [])
finally:
    ac.get_design_contract, pro._delivered = real_get, real_gdc2

print("== 11. a note carried forward may not speak for a rule the revision re-words (ONODE-94 r11) ==")
NOTE = ("TC-022 on origin/main already carries the expectation — exactly what B4/B6 require, so no "
        "test-design change is needed for this card.")
PUB94 = {"ticket": "ZZQ-94", "business_rules": ["B1 a row is written after the charge", "B2 the 500 is unchanged",
         "B3 reconciliation sees it", "B4 one row per gateway call", "B5 the audit is best-effort",
         "B6 the 409 path writes MISMATCH"], "notes": [NOTE, "The app is 'api'."]}
REWORDED = {**PUB94, "business_rules": PUB94["business_rules"][:5]
            + ["B6 the 409 path writes MISMATCH on its OWN row — one row per gateway CALL, not per txn_id"]}
ac.get_design_contract = lambda k: PUB94
try:
    errs = pro._check_notes_follow_rules(REWORDED)
    check("B6 re-worded, the note citing 'B4/B6' carried unchanged -> refused, naming B6 and the note",
          len(errs) == 1 and "B6 (re-worded)" in errs[0] and "B4 (" not in errs[0] and "TC-022" in errs[0], errs)
    check("the note rewritten in the same revision -> fine",
          pro._check_notes_follow_rules({**REWORDED, "notes": ["TC-022 must count the SUCCESS row too.",
                                                               "The app is 'api'."]}) == [])
    check("the note removed -> fine", pro._check_notes_follow_rules({**REWORDED, "notes": ["The app is 'api'."]}) == [])
    check("a revision that changes no rule leaves old notes alone", pro._check_notes_follow_rules(dict(PUB94)) == [])
    retired = {**PUB94, "business_rules": PUB94["business_rules"][:5],
               "obligation_ids": {"business_rules": ["B1", "B2", "B3", "B4", "B5"], "retired": ["B6"]}}
    check("a retired rule cited by a carried note -> refused as retired",
          any("B6 (retired)" in e for e in pro._check_notes_follow_rules(retired)), pro._check_notes_follow_rules(retired))
    check("'B60' is not 'B6'", pro._cited_ids("see B60 and XB6", ["B6"]) == [])
    ac.get_design_contract = lambda k: None
    check("a first version (nothing published) is not judged", pro._check_notes_follow_rules(REWORDED) == [])
finally:
    ac.get_design_contract = real_get
import inspect  # noqa: E402
check("the gate runs inside every save", '"revision.notes_follow_rules", _check_notes_follow_rules' in
      inspect.getsource(pro.save_design_contract))

print("== 12. a multi-call row counts the table by its key alone (ONODE-60 TC-022) ==")
TC022 = {"CaseID": "TC-022",
         "Steps": "Call POST /passes with JSON {'plate': 'W<dynamic_id>'} | Call POST /passes with JSON {'plate': 'V<dynamic_id>'}",
         "Post-Assertions": ("Execute SQL: SELECT count(*) FROM passes WHERE txn_id = 'txn-<dynamic_id>' -> Expected: 1; "
                             "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'V<dynamic_id>' -> Expected: 0; "
                             "Execute SQL: SELECT count(*) FROM payment_attempts WHERE txn_id = 'txn-<dynamic_id>' "
                             "AND outcome = 'MISMATCH' -> Expected: 1")}
errs = ath._validate_shared_key_counts([TC022])
check("the row as delivered before the fix (only the MISMATCH row counted) -> refused, naming the table and key",
      len(errs) == 1 and "payment_attempts" in errs[0] and "txn_id = 'txn-<dynamic_id>'" in errs[0], errs)
FIXED = {**TC022, "Post-Assertions": TC022["Post-Assertions"]
         + "; Execute SQL: SELECT count(*) FROM payment_attempts WHERE txn_id = 'txn-<dynamic_id>' -> Expected: 2"
         + "; Execute SQL: SELECT count(*) FROM payment_attempts WHERE txn_id = 'txn-<dynamic_id>' AND outcome = 'SUCCESS' -> Expected: 1"}
check("the row as fixed (count by key alone added) -> fine", ath._validate_shared_key_counts([FIXED]) == [])
check("a single-call row is not judged",
      ath._validate_shared_key_counts([{**TC022, "Steps": "Call POST /passes with JSON {'plate': 'W<dynamic_id>'}"}]) == [])
check("a count by the key alone, or by id, is not 'narrowed'",
      ath._validate_shared_key_counts([{**TC022, "Post-Assertions":
          "Execute SQL: SELECT count(*) FROM passes WHERE txn_id = 'txn-<dynamic_id>' -> Expected: 1"}]) == [])
check("the check runs inside every save (_row_errors)", "_validate_shared_key_counts(rows)" in
      inspect.getsource(ath._row_errors))

print("== 13. a card with no CSV of its own writes no spec of its own (ONODE-96) ==")
from core.guard_runtime import Block  # noqa: E402
from core.suite_files import suite_card  # noqa: E402
check("suite_card names the card a suite file is for",
      suite_card("tests/node_demo/ONODE-96.spec.ts") == "ONODE-96" and suite_card("tests\\x\\ZZQ-1.robot") == "ZZQ-1"
      and suite_card("tests/svc/ZZQ-2/TC-001.yaml") == "ZZQ-2")
check("…and none for a file no card owns",
      suite_card("tests/node_demo/health.spec.ts") is None and suite_card("tests/node_demo/perf/ZZQ-3.k6.js") is None)
MAINT = {"ticket": "ZZQ-96", "endpoints": [{"method": "SCRIPT", "path": "test_designs/ZZQ-16.csv"}],
         "modifies": {"cards": {"ZZQ-16": ["TC-015"]}}}
_o13 = ac.get_design_contract
set_issue_key("ZZQ-96")
try:
    def write(path, action="write_file"):
        return gh.own_suite_before(GuardCtx("Artemis", action, {"file_path": path, "content": "x"}, "playwright",
                                            {}, {}, None))
    ac.get_design_contract = lambda key: MAINT
    r = write("tests/node_demo/ZZQ-96.spec.ts")
    check("a maintenance card writing its own spec -> refused, naming the cards to amend",
          isinstance(r, Block) and "ZZQ-16: TC-015" in r.message and "test-maintenance" in r.message, r)
    check("…append_file and edit_file too",
          isinstance(write("tests/node_demo/ZZQ-96.spec.ts", "append_file"), Block)
          and isinstance(write("tests/node_demo/ZZQ-96.spec.ts", "edit_file"), Block))
    check("the amended card's spec is the work -> allowed", write("tests/node_demo/ZZQ-16.spec.ts") is None)
    ac.get_design_contract = lambda key: NOROWS
    check("a code card with no rows of its own -> refused too", isinstance(write("tests/svc/ZZQ-96.spec.ts"), Block))
    ac.get_design_contract = lambda key: {**CARD, "modifies": {"cards": {"ZZQ-60": ["TC-022"]}}}
    check("a card with rows of its own writes its spec", write("tests/svc/ZZQ-96.spec.ts") is None)
    ac.get_design_contract = lambda key: None
    check("no contract -> not judged", write("tests/svc/ZZQ-96.spec.ts") is None)
    check("a read is not judged", gh.own_suite_before(GuardCtx("Artemis", "read_file",
          {"file_path": "tests/svc/ZZQ-96.spec.ts"}, "playwright", {}, {}, None)) is None)
finally:
    ac.get_design_contract = _o13
    set_issue_key(None)
from core.guardrails import REGISTRY  # noqa: E402
check("registered and declared by Artemis", "tool.no_own_suite_without_rows" in REGISTRY and
      "- tool.no_own_suite_without_rows" in open(os.path.join(os.path.dirname(os.path.dirname(
          os.path.abspath(__file__))), "agents", "artemis", "role.md"), encoding="utf-8").read())

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
