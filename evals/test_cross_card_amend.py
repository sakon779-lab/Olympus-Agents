# -*- coding: utf-8 -*-
"""Cross-card amendments (core/amend_scope, 6 Nov 2026) — no LLM, no network, no git.

ONODE-23 added a UNIQUE txn_id; ONODE-12's and ONODE-16's delivered suites went red on QA main,
and each card's amend round was refused by the other card's red. Now the CHANGING card's contract
declares `modifies.cards`, its own Athena and Artemis amend the other cards' rows and tests in
its own PR, and a red that sits only in other cards' untouched specs becomes ONE automatic
design revision of the changing card. This proves every link: the module, Athena's save gate,
Themis's gate 2, the tests-must-pass hook, the branch-spec list, the choreography and
Prometheus's save.

    python evals/test_cross_card_amend.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LOOP_CHECKPOINT", "0")

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"   ← {str(detail)[:300]}"))
    if not cond:
        FAILURES.append(name)


from core import amend_scope as am  # noqa: E402

C23 = {"modifies": {"cards": {"ONODE-12": ["TC-003", "TC-017"], "ONODE-16": ["TC-016"]}}}
C12 = {"modifies": {"cases": ["TC-004"]}}
CONTRACTS = {"ONODE-23": C23, "ONODE-12": C12, "ONODE-16": {}}

print("== 1. the module ==")
check("declared(): own cases and other cards' rows, keys normalised",
      am.declared({"modifies": {"cases": ["TC-001"], "cards": {"onode-12": ["TC-003"]}}})
      == {"cases": ["TC-001"], "cards": {"ONODE-12": ["TC-003"]}})
check("declared() tolerates a missing / odd `modifies`",
      am.declared({}) == {"cases": [], "cards": {}} and am.declared({"modifies": "x"}) == {"cases": [], "cards": {}})
check("problems(): a good declaration passes", am.problems(C23, "ONODE-23") == [])
check("problems(): a card naming itself in `cards` is refused",
      any("itself" in p for p in am.problems({"modifies": {"cards": {"ONODE-23": ["TC-001"]}}}, "ONODE-23")))
check("problems(): a non-key, an empty list and a bad id are each named",
      len(am.problems({"modifies": {"cards": {"nope": ["TC-1"], "ONODE-1": [], "ONODE-2": ["x"]}}})) == 3,
      am.problems({"modifies": {"cards": {"nope": ["TC-1"], "ONODE-1": [], "ONODE-2": ["x"]}}}))
check("problems(): a string `modifies` and an unknown key are refused",
      am.problems({"modifies": "TC-003"}) and any("unknown" in p or "not a known" in p
                                                  for p in am.problems({"modifies": {"rows": []}})))
check("allowed_cases(): own file during its own round = its own modifies.cases",
      am.allowed_cases("ONODE-12", "ONODE-12", CONTRACTS.get) == ["TC-004"])
check("allowed_cases(): another card's file during ONODE-23's round = its own ∪ ONODE-23's cards entry",
      am.allowed_cases("ONODE-12", "ONODE-23", CONTRACTS.get) == ["TC-004", "TC-003", "TC-017"])
check("allowed_cases(): a card ONODE-23 does not name gets nothing extra",
      am.allowed_cases("ONODE-9", "ONODE-23", CONTRACTS.get) == [])
check("allowed_cases(): a loader that raises counts as nothing declared",
      am.allowed_cases("ONODE-12", "ONODE-23", lambda k: 1 / 0) == [])
check("brief(): nothing for a card that amends no other card (prompts stay byte-identical)",
      am.brief(C12, "ONODE-12") == "" and am.brief({}, "ONODE-1", "spec") == "")
b = am.brief(C23, "ONODE-23", "spec", "node_demo")
check("brief(spec) names each other card's spec, CSV and ids",
      "tests/node_demo/ONODE-12.spec.ts" in b and "test_designs/ONODE-16.csv" in b and "TC-016" in b, b)
b = am.brief(C23, "ONODE-23", "design")
check("brief(design) names each other card's CSV and ids, and the byte-identical rule",
      "test_designs/ONODE-12.csv: TC-003, TC-017" in b and "byte-identical" in b, b)

GATE_OUT = """Repo gates: FAILED
- node_demo-e2e: failed
    1) [chromium] › tests/node_demo/ONODE-16.spec.ts:453:7 › ONODE-16 — POST /passes › TC-016 reconciliation orders the suspicious list
       Error: duplicate key value violates unique constraint "passes_txn_id_unique"
         at tests\\node_demo\\ONODE-16.spec.ts:466:9
    2) [chromium] › tests/node_demo/ONODE-9.spec.ts:12:3 › something without a case id
    1 failed
      tests/node_demo/ONODE-16.spec.ts:453:7 › ONODE-16 › TC-016 reconciliation orders the suspicious list
    165 passed"""
reds = am.red_in_other_cards(GATE_OUT, "ONODE-12", ["tests/node_demo/ONODE-12.spec.ts"])
check("red_in_other_cards(): the other cards' failing tests, by card, ids from the line",
      reds == {"ONODE-16": ["TC-016"], "ONODE-9": ["?"]}, reds)
check("…the own card's and a touched file's failures are left out",
      am.red_in_other_cards(GATE_OUT.replace("ONODE-16", "ONODE-12"), "ONODE-12", []) == {"ONODE-9": ["?"]}
      and am.red_in_other_cards(GATE_OUT, "ONODE-23", ["tests/node_demo/ONODE-16.spec.ts"]) == {"ONODE-9": ["?"]})
check("…a green run names nothing", am.red_in_other_cards("Repo gates: PASSED\n- e2e: passed", "ONODE-12") == {})
line = am.format_red({"ONODE-16": ["TC-016"], "ONODE-9": ["?"]})
check("format_red / parse_red round-trip", line == "RED ELSEWHERE: ONODE-16: TC-016; ONODE-9: ?"
      and am.parse_red("⛔ BLOCKED …\n⛔ " + line) == {"ONODE-16": ["TC-016"], "ONODE-9": ["?"]}, line)
check("parse_red(): no line = {}", am.parse_red("BLOCKED: no CSV") == {})
req = am.revision_request("ONODE-23", {"ONODE-16": ["TC-016"]})
check("revision_request() tells Prometheus what to declare and that the code is merged",
      "modifies" in req and "cards" in req and "ONODE-16: TC-016" in req and "already merged" in req, req)

print("\n== 2. Athena's save gate: the allowed set follows the CURRENT card ==")
import core.artifact_diff as ad  # noqa: E402
import core.agent_context as ac  # noqa: E402
from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Athena"
import agents.athena.agent as at  # noqa: E402

DELIVERED = [{"CaseID": "TC-003", "ExpectedResult": "201 txn_1"}, {"CaseID": "TC-004", "ExpectedResult": "201 ' txn_1 '"},
             {"CaseID": "TC-005", "ExpectedResult": "402"}]
_orig = (ad.delivered_rows, at._load_contract, ac._issue_key)
ad.delivered_rows = lambda ws, rel: (list(DELIVERED), True)
at._load_contract = CONTRACTS.get
try:
    ac.set_issue_key("ONODE-23")
    amended = [dict(r) for r in DELIVERED]
    amended[0]["ExpectedResult"] = "201 txn_<dynamic_id>"
    check("ONODE-23's round may change ONODE-12's TC-003 (declared in ONODE-23's modifies.cards)",
          at._check_amend_scope("ONODE-12.csv", amended, "") == "")
    amended[2]["ExpectedResult"] = "402 reworded"
    msg = at._check_amend_scope("ONODE-12.csv", amended, "")
    check("…but not TC-005, and the refusal names modifies.cards", "TC-005" in msg and "cards" in msg, msg)
    ac.set_issue_key("ONODE-12")
    own = [dict(r) for r in DELIVERED]
    own[1]["ExpectedResult"] = "201 changed"
    check("ONODE-12's own round may change TC-004 (its own modifies.cases)",
          at._check_amend_scope("ONODE-12.csv", own, "") == "")
    own[0]["ExpectedResult"] = "201 changed"
    check("…and not TC-003 — another card's declaration is not its own",
          "TC-003" in at._check_amend_scope("ONODE-12.csv", own, ""))
    ac.set_issue_key("ONODE-12")
    from core.amend_scope import disputed_cases
    import tempfile as _tf
    import core.amend_scope as _am
    os.environ["CHAIN_STATE_DIR"] = _tf.mkdtemp(prefix="disputed_")
    _am.record_disputed(disputed_cases("THIS IS A REVISION\n  - CSV DISPUTE: ONODE-12: TC-003 — the row expects 'a'; "
                                       "the run shows 'b'"))
    check("ONODE-53: a row a QA run disputed is the round's own work — its correction is not refused as delivered",
          at._check_amend_scope("ONODE-12.csv", own, "") == "", at._check_amend_scope("ONODE-12.csv", own, ""))
    check("…and gate 2 hears the same answer: allowed_cases itself admits it (one list, not two)",
          "TC-003" in _am.allowed_cases("ONODE-12", "ONODE-12", lambda k: None))
    _am.clear_disputed("ONODE-12")
    check("…until the card's tests pass (cleared)", _am.disputed_for("ONODE-12") == [])
    del os.environ["CHAIN_STATE_DIR"]
    ac.set_issue_key(None)
    check("no card in context = the file's own declaration only",
          at._check_amend_scope("ONODE-12.csv", own, "") != "" and at._check_amend_scope("ONODE-12.csv", DELIVERED, "") == "")
finally:
    ad.delivered_rows, at._load_contract = _orig[0], _orig[1]
    ac.set_issue_key(_orig[2])

print("\n== 2b. a save carrying only some rows is a partial amendment: the rest stay verbatim ==")
_orig2b = (ad.delivered_rows,)
ad.delivered_rows = lambda ws, rel: (list(DELIVERED), True) if rel.endswith("ONODE-12.csv") else ([], False)
try:
    amended = dict(DELIVERED[2], ExpectedResult="402 masked")
    merged, note = at._merge_partial_amendment("ONODE-12.csv", [amended])
    check("one row given → merged over the delivered file: same count and order, that row replaced, the rest verbatim",
          len(merged) == len(DELIVERED) and merged[2]["ExpectedResult"] == "402 masked"
          and [r["CaseID"] for r in merged] == [r["CaseID"] for r in DELIVERED]
          and merged[0] == {k: v for k, v in DELIVERED[0].items() if k in at.CSV_COLUMNS}
          and "partial amendment" in note and "TC-005" in note, (merged, note))
    full = [dict(r) for r in DELIVERED]
    check("every CaseID given → a whole-file save, untouched", at._merge_partial_amendment("ONODE-12.csv", full) == (full, ""))
    new = [dict(DELIVERED[0], CaseID="TC-099")]
    merged, note = at._merge_partial_amendment("ONODE-12.csv", new)
    check("a new CaseID alone → ADDED at the end, the delivered rows kept (r11: adding one row meant re-typing 25)",
          len(merged) == len(DELIVERED) + 1 and merged[-1]["CaseID"] == "TC-099" and "['TC-099'] added" in note, (merged, note))
    check("no delivered version → untouched", at._merge_partial_amendment("ONODE-99.csv", [amended]) == ([amended], ""))
    # ONODE-35 r3 (8 Nov 2026): rows whose obligations moved to unit could be neither kept nor removed
    gone = DELIVERED[1]["CaseID"]
    merged, note = at._merge_partial_amendment("ONODE-12.csv", [{"CaseID": gone, "retire": True}, amended])
    check("{'CaseID': …, 'retire': true} drops that delivered row; the others stay, the amended one replaced",
          [r["CaseID"] for r in merged] == [r["CaseID"] for r in DELIVERED if r["CaseID"] != gone]
          and any(r["ExpectedResult"] == "402 masked" for r in merged) and f"['{gone}'] retired" in note, (merged, note))
    from core.artifact_diff import check_amend_scope as _cas, diff_by_key as _dbk, rows_by_case_id as _rbc
    d = _dbk(_rbc(DELIVERED), _rbc(merged))
    check("…and the amend-scope check still decides: an undeclared retire is refused, a declared one passes",
          any(gone in p and "REMOVED" in p for p in _cas(d, [DELIVERED[2]["CaseID"]]))
          and _cas(d, [gone, DELIVERED[2]["CaseID"]]) == [], _cas(d, []))
    # ONODE-50 r3 (9 Nov 2026): a refused full save, then a fix of ONE row — the other rewrites stay
    import core.agent_context as _ac2
    _ac2.set_issue_key("ONODE-12")
    at._DRAFTS.clear()
    rewritten = [dict(r) for r in DELIVERED] + [dict(DELIVERED[0], CaseID="TC-099", Description="new, broken")]
    rewritten[1] = dict(rewritten[1], Steps="Open GET /web/x; tap 'b'")
    at._DRAFTS[at._draft_key("ONODE-12.csv")] = rewritten          # what a refused save leaves
    fixed = dict(rewritten[-1], Description="new, fixed")
    merged, note = at._merge_partial_amendment("ONODE-12.csv", [fixed])
    check("a fix of one row after a REFUSED save builds on that save: its other rewrite is kept, not reset",
          merged[1]["Steps"] == "Open GET /web/x; tap 'b'" and merged[-1]["Description"] == "new, fixed"
          and len(merged) == len(rewritten) and "draft" in note, (note, merged[1].get("Steps")))
    at._DRAFTS.clear()
    merged, note = at._merge_partial_amendment("ONODE-12.csv", [fixed])
    check("…with no draft (a new round) the partial save builds on origin/main as before",
          merged[1].get("Steps") == DELIVERED[1].get("Steps") and "partial amendment" in note)
    _ac2.set_issue_key(None)
finally:
    ad.delivered_rows = _orig2b[0]

print("\n== 2c. Athena's save judges an amendment by what it changes (ONODE-32 / ONODE-8) ==")
_o2c = (ad.delivered_rows, at._row_errors)
LEGACY = [{"CaseID": "TC-001", "ExpectedResult": "201", "Post-Assertions": "constant"}, {"CaseID": "TC-014", "ExpectedResult": "200 clear txn"}]
ad.delivered_rows = lambda ws, rel: (list(LEGACY), True) if rel.endswith("ONODE-8.csv") else ([], False)
at._row_errors = lambda fn, rows, c: [f"[{r['CaseID']}] not scoped" for r in rows if r.get("Post-Assertions") == "constant"] \
    + [f"[{r['CaseID']}] bad mask" for r in rows if "WRONG" in str(r.get("ExpectedResult"))]
try:
    from core.artifact_diff import delta_errors as _de
    rows_ok = [LEGACY[0], {"CaseID": "TC-014", "ExpectedResult": "200 ****_6"}]
    check("a legacy row's old finding is the file's, not the amendment's",
          _de(lambda rs: at._row_errors("ONODE-8.csv", rs, None), LEGACY, rows_ok) == [])
    rows_bad = [LEGACY[0], {"CaseID": "TC-014", "ExpectedResult": "200 WRONG"}]
    check("…a finding the amendment introduces still refuses",
          _de(lambda rs: at._row_errors("ONODE-8.csv", rs, None), LEGACY, rows_bad) == ["[TC-014] bad mask"])
finally:
    ad.delivered_rows, at._row_errors = _o2c

print("\n== 3. Themis gate 2: every CSV on the branch, in scope, the amended rows valid for THEIR card ==")
settings.CURRENT_AGENT_NAME = "Themis"
import agents.themis.agent as tm  # noqa: E402
tmp = tempfile.mkdtemp(prefix="olympus_cross_")
os.makedirs(os.path.join(tmp, "test_designs"))


def write_csv(key, rows):
    import csv
    p = os.path.join(tmp, "test_designs", f"{key}.csv")
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["CaseID", "ExpectedResult"])
        w.writeheader()
        w.writerows(rows)


BASE = {"ONODE-12": list(DELIVERED), "ONODE-16": [{"CaseID": "TC-016", "ExpectedResult": "200 ordered"}],
        "ONODE-23": []}
_orig = (tm._athena_csv_path, tm.get_design_contract, tm._row_validator_errors, ad.delivered_rows)
tm._athena_csv_path = lambda key: os.path.join(tmp, "test_designs", f"{key}.csv")
tm.get_design_contract = CONTRACTS.get
tm._row_validator_errors = lambda key, rows, c: []
ad.delivered_rows = lambda ws, rel: (list(BASE.get(rel.split("/")[-1][:-4], [])), rel.split("/")[-1][:-4] in BASE)
try:
    write_csv("ONODE-23", [{"CaseID": "TC-001", "ExpectedResult": "201"}])
    errs = tm._validate_amend_scope("ONODE-23", C23)
    check("a declared card whose CSV is not on the branch is a gap",
          any("ONODE-12" in e and "not on the test-design branch" in e for e in errs)
          and any("ONODE-16" in e for e in errs), errs)
    a12 = [dict(r) for r in DELIVERED]
    a12[0]["ExpectedResult"] = "201 txn_<dynamic_id>"
    write_csv("ONODE-12", a12)
    write_csv("ONODE-16", [{"CaseID": "TC-016", "ExpectedResult": "200 ordered, distinct txn_ids"}])
    errs = tm._validate_amend_scope("ONODE-23", C23)
    check("declared rows amended, nothing else touched → clean (TC-017 declared but unchanged is advisory: "
          "its amendment may already be on origin/main — ONODE-29 r15)", errs == [], errs)
    c23b = {"modifies": {"cards": {"ONODE-12": ["TC-003"], "ONODE-16": ["TC-016"]}}}
    check("…with the declaration matching the change, gate 2 is clean", tm._validate_amend_scope("ONODE-23", c23b) == [])
    a12[2]["ExpectedResult"] = "402 reworded"
    write_csv("ONODE-12", a12)
    errs = tm._validate_amend_scope("ONODE-23", c23b)
    check("an undeclared change in another card's CSV is refused, prefixed with that card",
          any(e.startswith("ONODE-12: TC-005") and "CHANGED" in e for e in errs), errs)
    tm._row_validator_errors = lambda key, rows, c: ([f"row cites unknown id for {key}"] if key == "ONODE-16"
                                                     and any("distinct" in str(r.get("ExpectedResult")) for r in rows) else [])
    errs = tm._validate_amend_scope("ONODE-23", c23b)
    check("an amended row that fails ITS card's validators is refused, judged by that card's contract",
          any(e == "ONODE-16: row cites unknown id for ONODE-16" for e in errs), errs)
    # ONODE-29's first live cross-card round (7 Nov 2026): the whole ONODE-8 file was re-validated
    # under today's rules and 23 untouched legacy rows refused the round twice. Only the AMENDED
    # rows of another card are judged; an unchanged delivered row is what it was.
    # r8 (7 Nov 2026): judging the changed rows ALONE made the file-level Covers check report every
    # other id of the card uncovered. The validators see the WHOLE file, branch and delivered, and
    # only an error the delivered file did not already have is the amendment's.
    def _val(key, rows, c):
        errs = []
        if key == "ONODE-12":
            errs.append("3 legacy rows have no Covers")                       # pre-existing, both versions
            if any("<dynamic_id>" in str(r.get("ExpectedResult")) for r in rows):
                errs.append("[TC-003] Post-Assertions query is not scoped")  # introduced by the amendment
        return errs
    tm._row_validator_errors = _val
    errs = tm._validate_amend_scope("ONODE-23", c23b)
    check("an error the delivered file already had is not reported; one the amendment introduced is",
          "ONODE-12: [TC-003] Post-Assertions query is not scoped" in errs
          and not any("legacy rows have no Covers" in e for e in errs), errs)
    seen = {}
    tm._row_validator_errors = lambda key, rows, c: seen.setdefault(key, []).append(len(rows)) or []
    tm._validate_amend_scope("ONODE-23", c23b)
    check("…the validators ran over the whole file both times (branch, then delivered)",
          seen.get("ONODE-12") == [len(a12), len(DELIVERED)] and seen.get("ONODE-16") == [1, 1], seen)
    tm._row_validator_errors = lambda key, rows, c: []
    ad.delivered_rows = lambda ws, rel: ([], False)
    check("no baseline readable = fail open (not evidence of a rewrite)",
          tm._validate_amend_scope("ONODE-23", c23b) == [])
finally:
    tm._athena_csv_path, tm.get_design_contract, tm._row_validator_errors, ad.delivered_rows = _orig

print("\n== 4. the tests-must-pass hook names the red that is not this round's ==")
import core.guard_hooks as gh  # noqa: E402
from core.guard_runtime import GuardCtx, Note  # noqa: E402
_orig = (gh._branch_changed_files, ac._issue_key)
gh._branch_changed_files = lambda: ["tests/node_demo/ONODE-12.spec.ts"]
try:
    ac.set_issue_key("ONODE-12")
    st = {"written": ["tests/node_demo/ONODE-12.spec.ts"]}
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {},
                                            {"output": GATE_OUT}))
    check("red only in other cards' untouched specs → a Note telling Artemis to report it, not fix it",
          isinstance(out, Note) and "RED ELSEWHERE: ONODE-16: TC-016" in out.text and "do NOT edit" in out.text, out)
    check("…the gate stays shut and the red is in the guard state",
          st["passed"] is False and st["red_elsewhere"] == {"ONODE-16": ["TC-016"], "ONODE-9": ["?"]}, st)
    own_red = GATE_OUT + "\n      tests/node_demo/ONODE-12.spec.ts:10:3 › ONODE-12 › TC-001 rejects"
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {},
                                            {"output": own_red}))
    check("a red of its own as well → no Note (fix on fail), the others still recorded",
          out is None and st["red_elsewhere"].get("ONODE-16") == ["TC-016"], (out, st))
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {},
                                            {"output": "Repo gates: PASSED\n- e2e: passed\nTest files the passing gates ran: ONODE-12.spec.ts (3 lines)"}))
    check("a green run clears it", out is None and st["passed"] is True and st["red_elsewhere"] == {}, st)
    # ONODE-29 r10: a card DECLARED in modifies.cards is this round's work, never "elsewhere"
    import core.tools.apollo_client as apc  # noqa: E402
    _gdc4 = apc.get_design_contract
    apc.get_design_contract = lambda k: {"modifies": {"cards": {"ONODE-16": ["TC-016"]}}} if k == "ONODE-12" else {}
    try:
        st = {"written": ["tests/node_demo/ONODE-12.spec.ts"]}
        declared_only = "Repo gates: FAILED\n- e2e: failed\n      tests/node_demo/ONODE-16.spec.ts:40:3 › ONODE-16 › TC-016 ordering"
        out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {}, {"output": declared_only}))
        check("a red only in a DECLARED card → a Note to amend those tests herself, no red_elsewhere",
              isinstance(out, Note) and "YOURS to amend" in out.text and "ONODE-16: TC-016" in out.text
              and st["red_elsewhere"] == {}, (out, st))
        out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {}, {"output": GATE_OUT}))
        check("…with an undeclared card red as well, the undeclared one is RED ELSEWHERE and the declared one is not",
              isinstance(out, Note) and "RED ELSEWHERE" in out.text and "ONODE-9" in st["red_elsewhere"]
              and "ONODE-16" not in st["red_elsewhere"], (out, st))
    finally:
        apc.get_design_contract = _gdc4
    # the branch-spec list follows the declaration
    import core.tools.apollo_client as apc
    _gdc = apc.get_design_contract
    apc.get_design_contract = lambda k: C23 if k == "ONODE-23" else {}
    gh._branch_changed_files = lambda: ["tests/node_demo/ONODE-23.spec.ts", "tests/node_demo/ONODE-12.spec.ts",
                                        "tests/node_demo/ONODE-9.spec.ts", "test_designs/ONODE-12.csv"]
    try:
        ac.set_issue_key("ONODE-23")
        specs = gh._branch_specs()
        check("_branch_specs(): the card's own spec and the declared cards' specs, not a third card's",
              specs == ["tests/node_demo/ONODE-23.spec.ts", "tests/node_demo/ONODE-12.spec.ts"], specs)
        ac.set_issue_key("ONODE-9")
        check("…a card that declares nothing lists its own only", gh._branch_specs() == ["tests/node_demo/ONODE-9.spec.ts"])
    finally:
        apc.get_design_contract = _gdc
finally:
    gh._branch_changed_files = _orig[0]
    ac.set_issue_key(_orig[1])

print("\n== 4b. many cards red at once = the environment, not a card's amendment ==")
import json as _json  # noqa: E402
from core.amend_scope import environment_red, failing_count, failures_from_report, parse_red, red_in_other_cards  # noqa: E402
rep = os.path.join(tempfile.mkdtemp(prefix="olympus_rep_"), "node_demo.json")
with open(rep, "w", encoding="utf-8") as f:
    _json.dump({"suites": [{"title": "ONODE-8 — buy", "file": "ONODE-8.spec.ts", "specs": [
        {"title": "TC-008 whitespace plate", "file": "ONODE-8.spec.ts", "line": 162, "column": 7,
         "tests": [{"status": "unexpected", "results": [{"status": "failed"}]}]},
        {"title": "TC-001 fine", "file": "ONODE-8.spec.ts", "line": 10, "column": 7,
         "tests": [{"status": "expected", "results": [{"status": "passed"}]}]},
        {"title": "TC-002 flaky then green", "file": "ONODE-8.spec.ts", "line": 20, "column": 7,
         "tests": [{"status": "flaky", "results": [{"status": "failed"}, {"status": "passed"}]}]}],
        "suites": [{"title": "nested", "specs": [{"title": "TC-009 x", "file": "ONODE-8.spec.ts", "line": 30, "column": 7,
                                                  "tests": [{"status": "unexpected", "results": [{"status": "failed"}]}]}]}]},
        {"title": "ONODE-12 — txn", "file": "ONODE-12.spec.ts", "specs": [
            {"title": "TC-021 reads back", "file": "ONODE-12.spec.ts", "line": 394, "column": 7,
             "tests": [{"status": "unexpected", "results": [{"status": "failed"}]}]}]}]}, f)
fl = failures_from_report(rep)
check("every unexpected test, nested suites included, as `file:line:col › suite › title`; flaky/passed left out",
      fl == ["ONODE-8.spec.ts:162:7 › ONODE-8 — buy › TC-008 whitespace plate",
             "ONODE-8.spec.ts:30:7 › ONODE-8 — buy › nested › TC-009 x",
             "ONODE-12.spec.ts:394:7 › ONODE-12 — txn › TC-021 reads back"], fl)
check("an unreadable report is an empty list", failures_from_report(rep + ".nope") == [])
section = f"Repo gates: FAILED\n- e2e: failed\nFailing tests ({len(fl)}, from the JSON report; the gate's text above is truncated):\n" + "\n".join(f"  {x}" for x in fl)
every = red_in_other_cards(section, "", ())
check("the section feeds the red detector with every card", every == {"ONODE-12": ["TC-021"], "ONODE-8": ["TC-008", "TC-009"]}, every)
check("failing_count reads the section's count", failing_count(section) == 3 and failing_count("Repo gates: FAILED") == 0)
check("2 cards / 3 tests is a card's red, not the environment", environment_red(every, 3) == "")
big = {f"ONODE-{i}": ["TC-001"] for i in range(1, 10)}
msg = environment_red(big, 146)
check("9 cards / 146 tests is named ENVIRONMENT RED", msg.startswith("ENVIRONMENT RED: 146 failing test(s) across 9 card(s)") and "ONODE-1, " in msg, msg)
check("…and so is one card with more than OLYMPUS_RED_TESTS_MAX tests", environment_red({"ONODE-8": ["?"]}, 40).startswith("ENVIRONMENT RED"))
_orig = (gh._branch_changed_files, ac._issue_key)
gh._branch_changed_files = lambda: ["tests/node_demo/ONODE-29.spec.ts"]
try:
    ac.set_issue_key("ONODE-29")
    st = {"written": ["tests/node_demo/ONODE-29.spec.ts"]}
    wide = "Repo gates: FAILED\n- e2e: failed\nFailing tests (146, from the JSON report; the gate's text above is truncated):\n" + "\n".join(
        f"  ONODE-{i}.spec.ts:{10 + i}:7 › ONODE-{i} › TC-00{i % 9 + 1} x" for i in range(1, 10))
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {}, {"output": wide}))
    check("the hook: ENVIRONMENT RED → a Note to report it to a person, no red_elsewhere (no auto revision)",
          isinstance(out, Note) and "ENVIRONMENT RED: 146" in out.text and "do NOT edit" in out.text
          and st["red_elsewhere"] == {} and st["env_red"].startswith("ENVIRONMENT RED"), (out, st))
    check("...and on_deploy_done sees no RED ELSEWHERE line in such a summary", parse_red("BLOCKED — " + st["env_red"]) == {})
finally:
    gh._branch_changed_files = _orig[0]
    ac.set_issue_key(_orig[1])

print("\n== 4c. Hermes: the contract's QA-isolation claims must be true of the compose ==")
import agents.hermes.agent as hm  # noqa: E402
comp = os.path.join(tempfile.mkdtemp(prefix="olympus_comp_"), "docker-compose.qa.yml")
open(comp, "w", encoding="utf-8").write("services:\n  app:\n    environment:\n      - PAYMENT_GATEWAY_BREAKER_THRESHOLD=${BREAKER_THRESHOLD:-1000000}\n")
C29 = {"shared_state": [
    {"what": "the per-client rate limiter on POST /passes", "qa_isolation": "QA compose sets PASSES_RATE_LIMIT_MAX=1000000 so the parallel regression never trips it"},
    {"what": "the breaker", "qa_isolation": "QA compose sets PAYMENT_GATEWAY_BREAKER_THRESHOLD=1000000; proven by unit tests"}]}
g = hm._qa_isolation_gaps(C29, comp)
check("a claimed variable the compose never sets is named; the one it sets is not",
      len(g) == 1 and g[0].startswith("PASSES_RATE_LIMIT_MAX=1000000 (the per-client rate limiter") and "never does" in g[0], g)
open(comp, "a", encoding="utf-8").write("      - PASSES_RATE_LIMIT_MAX=${PASSES_RATE_LIMIT_MAX:-1000000}\n")
check("…set, the claim holds", hm._qa_isolation_gaps(C29, comp) == [])
check("no claims / no compose = nothing to say", hm._qa_isolation_gaps({"shared_state": [{"what": "x", "qa_isolation": "the suite uses unique plates"}]}, comp) == []
      and hm._qa_isolation_gaps(C29, comp + ".nope") == [])
# ONODE-35 (8 Nov 2026): "the MAX=0 kill switch" in prose halted the deploy, while the two settings
# the claim really named (no value: "high enough") were never checked
C35 = {"shared_state": [{"what": "the per-client and global rate limiters", "qa_isolation":
       "QA compose sets PASSES_RATE_LIMIT_MAX and PASSES_RATE_LIMIT_GLOBAL_MAX high enough "
       "(e.g. 1000000); the limiter (per-IP bucket, X-API-Key ignored, MAX=0 kill switch) is proven by unit tests"}]}
g = hm._qa_isolation_gaps(C35, comp)
check("a word in prose ('MAX=0', 'X-API-Key') is not a setting; a variable named without a value is",
      len(g) == 1 and g[0].startswith("PASSES_RATE_LIMIT_GLOBAL_MAX (the per-client") and "MAX=0" not in g[0], g)
open(comp, "a", encoding="utf-8").write("      - PASSES_RATE_LIMIT_GLOBAL_MAX=${PASSES_RATE_LIMIT_GLOBAL_MAX:-1000000}\n")
check("…set, the claim holds", hm._qa_isolation_gaps(C35, comp) == [])

print("\n== 4d. a header this contract newly requires: the delivered rows that call without it (ONODE-42) ==")
from core import amend_scope as asc  # noqa: E402
C42 = {"ticket": "ONODE-42",
       "endpoints": [{"method": "GET", "path": "/passes/reconciliation"}],
       "error_contract": [{"condition": "X-Reconciliation-Token header absent, empty, or not equal to RECONCILIATION_TOKEN",
                           "status": 401, "body": {"detail": "unauthorized"}}]}
CSVS = {"ONODE-16": [{"CaseID": "TC-012", "Steps": "Call GET /passes/reconciliation"},
                     {"CaseID": "TC-013", "Steps": "Call POST /passes with body {...}"},
                     {"CaseID": "TC-017", "Steps": "Call GET /passes/reconciliation with no body and no query parameters"}],
        "ONODE-32": [{"CaseID": "TC-009", "Steps": "Call GET /passes/reconciliation | Call GET /passes/<dynamic_id>"},
                     {"CaseID": "TC-010", "Steps": "Call GET /passes/reconciliation/extra"}],
        "ONODE-29": [{"CaseID": "TC-024", "Steps": "Call GET /passes/reconciliation with header X-Reconciliation-Token: qa"}]}
check("the header an error says is absent is newly required on the contract's endpoint",
      asc.required_headers(C42) == {("GET", "/passes/reconciliation"): {"X-Reconciliation-Token"}}, asc.required_headers(C42))
m = asc.rows_missing_header(C42, {}, CSVS)
check("rows calling it without the header are named; another endpoint, a longer path and a row that sends it are not",
      m == {"ONODE-16": ["TC-012", "TC-017"], "ONODE-32": ["TC-009"]}, m)
check("…declared rows are not named again",
      asc.rows_missing_header(dict(C42, modifies={"cards": {"ONODE-16": ["TC-012", "TC-017"], "ONODE-32": ["TC-009"]}}),
                              {}, CSVS) == {})
check("…an own delivered row is declared in modifies.cases",
      asc.rows_missing_header(C42, {}, {"ONODE-42": [{"CaseID": "TC-001", "Steps": "Call GET /passes/reconciliation"}]})
      == {"ONODE-42": ["TC-001"]})
D16 = {"ONODE-16": {"endpoints": C42["endpoints"], "error_contract": C42["error_contract"]}}
check("a header a delivered contract already required is not new (its rows send it, or test its absence)",
      asc.required_headers(C42, D16) == {} and asc.rows_missing_header(C42, D16, CSVS) == {})
check("a contract adding no header requirement asks nothing",
      asc.required_headers({"endpoints": C42["endpoints"], "error_contract": [
          {"condition": "txn_id reused for a different purchase", "status": 409, "body": {"detail": "x"}}]}) == {})
check("a path parameter matches its value",
      asc._endpoint_re("GET", "/passes/:id").search("Call GET /passes/<dynamic_id>")
      and asc._endpoint_re("GET", "/passes/{id}").search("Call GET /passes/7?x=1")
      and not asc._endpoint_re("GET", "/passes/:id").search("Call GET /passes"))
import agents.prometheus.agent as _pm  # noqa: E402
_o = (_pm._delivered, _pm._delivered_csvs)
_pm._delivered, _pm._delivered_csvs = (lambda key: {}), (lambda: CSVS)
try:
    errs = _pm._check_rows_a_header_breaks(C42)
    check("Prometheus's save names them and the modifies.cards to declare",
          len(errs) == 1 and "X-Reconciliation-Token" in errs[0] and '"ONODE-16": ["TC-012", "TC-017"]' in errs[0]
          and "ONODE-32: TC-009" in errs[0], errs)
    _pm._delivered_csvs = lambda: (_ for _ in ()).throw(RuntimeError("no clone"))
    check("…and fails open without the QA clone", _pm._check_rows_a_header_breaks(C42) == [])
finally:
    _pm._delivered, _pm._delivered_csvs = _o
from core.guardrails import REGISTRY as _REG  # noqa: E402
from core.roles import load_role as _lr  # noqa: E402
check("contract.delivered_rows_affected is registered and Prometheus declares it",
      "contract.delivered_rows_affected" in _REG and "contract.delivered_rows_affected" in _lr("Prometheus").guardrails)

print("\n== 4e. examples agree with the delivered oracles of the same endpoint (ONODE-23 pricing) ==")
from core.oracle_agreement import disagreements  # noqa: E402
_RULE = ("def expected(payload):\n"
         "    rates = {'car': %d, 'motorcycle': 600}\n"
         "    return {'price': rates[payload.get('vehicle')] * payload.get('months'), 'status': 'ACTIVE'}\n")
EP = [{"method": "POST", "path": "/passes"}]
D = {"ONODE-8": {"endpoints": EP, "rules_code": _RULE % 1500},
     "ONODE-12": {"endpoints": EP, "rules_code": _RULE % 1500},
     "ONODE-29": {"endpoints": [{"method": "GET", "path": "/x"}], "rules_code": _RULE % 1}}
C23 = {"ticket": "ONODE-23", "endpoints": EP, "worked_examples": [
    {"input": {"vehicle": "car", "months": 1, "existing_pass": None}, "expected": {"price": 500, "status": "ACTIVE"}},
    {"input": {"vehicle": "car", "months": 1, "existing_pass": {"price": 500}}, "expected": {"price": 500}},
    {"input": {"vehicle": "motorcycle", "months": 2}, "expected": {"price": 1200}}]}
d = disagreements(C23, D)
check("a price two delivered oracles of the endpoint agree on, and this example contradicts, is named",
      len(d) == 1 and d[0].startswith("worked_examples W1") and "ONODE-12, ONODE-8 compute 1500" in d[0], d)
check("…an example with a new input the delivered oracle never reads (the stored pass) is not judged",
      not any("W2" in x for x in d))
check("…one delivered oracle alone is not a majority (the same key may mean another thing there)",
      disagreements(C23, {"ONODE-8": D["ONODE-8"]}) == [])
check("…another endpoint's oracle never votes", disagreements(C23, {"ONODE-29": D["ONODE-29"], "X-1": D["ONODE-29"]}) == [])
check("…a card this contract declares it changes does not vote",
      disagreements(dict(C23, modifies={"cards": {"ONODE-8": ["TC-001"]}}), D) == [])
check("…an oracle that raises or answers None is skipped",
      disagreements(C23, {"A-1": {"endpoints": EP, "rules_code": "def expected(p):\n    return None\n"},
                          "A-2": {"endpoints": EP, "rules_code": "def expected(p):\n    raise ValueError()\n"}}) == [])
check("contract.delivered_oracles_agree is registered and Prometheus declares it",
      "contract.delivered_oracles_agree" in _REG and "contract.delivered_oracles_agree" in _lr("Prometheus").guardrails)

print("\n== 5. the choreography: one automatic design revision, then a person ==")
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="chain_state_")  # disputes file off the real logs/
import a2a.choreography as ch  # noqa: E402
import agents.artemis.agent as ar  # noqa: E402
_orig = (ar.run_artemis_task, ch._acceptance_ids, dict(ch._CROSS_CARD_REVISIONS))
ar.run_artemis_task = lambda task, **kw: ("⛔ BLOCKED — my suite is green; the only red is another card's.\n"
                                    "⛔ RED ELSEWHERE: ONODE-16: TC-016")
ch._acceptance_ids = lambda key: ["B1"]
try:
    ch._CROSS_CARD_REVISIONS.clear()
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-23"}})
    types = [e["type"] for e in ev]
    check("red elsewhere → tests.failed AND design.requested for the same card",
          types == ["tests.failed", "design.requested"], types)
    dr = ev[1]["payload"]
    check("…the revision carries the request to declare modifies.cards, from Artemis's run",
          "modifies" in dr["gaps"][0] and "ONODE-16: TC-016" in dr["gaps"][0]
          and dr["requested_by"].startswith("Artemis") and dr["revision"] == 0, dr)
    check("…tests.failed says a revision was started", ev[0]["payload"].get("cross_card_revision") == 1
          and ev[0]["payload"].get("red_elsewhere") == {"ONODE-16": ["TC-016"]})
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-23"}})
    check("a second red-elsewhere for the same card = tests.failed only (cap 1, a person decides)",
          [e["type"] for e in ev] == ["tests.failed"] and "cross_card_revision" not in ev[0]["payload"])
    ar.run_artemis_task = lambda task, **kw: "⛔ BLOCKED — no test design CSV for ONODE-23"
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-24"}})
    check("a blocked round with no RED ELSEWHERE line = tests.failed as before",
          [e["type"] for e in ev] == ["tests.failed"] and "cross_card_revision" not in ev[0]["payload"])
    ar.run_artemis_task = lambda task, **kw: "✅ 23/23 passed, PR #1 opened"
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-24"}})
    check("a green round = tests.passed as before", [e["type"] for e in ev] == ["tests.passed"])
    # the card hears it in the comment
    import core.tools.jira_ops as jo
    NOTES = []
    _add = getattr(jo, "add_issue_comment", None)
    jo.add_issue_comment = lambda key, body: NOTES.append((key, body))
    try:
        ch.on_tests_failed({"payload": {"issue_key": "ONODE-23", "summary": "⛔ BLOCKED …", "cross_card_revision": 1,
                                        "red_elsewhere": {"ONODE-16": ["TC-016"]}}})
        check("the tests.failed comment says the revision was started automatically and why",
              NOTES and "started automatically" in NOTES[0][1] and "ONODE-16" in NOTES[0][1], NOTES)
        NOTES.clear()
        ch.on_tests_failed({"payload": {"issue_key": "ONODE-23", "summary": "⛔ BLOCKED …"}})
        check("…and the plain red keeps the old wording", NOTES and "Decide:" in NOTES[0][1], NOTES)
    finally:
        if _add is not None:
            jo.add_issue_comment = _add
finally:
    ar.run_artemis_task, ch._acceptance_ids = _orig[0], _orig[1]
    ch._CROSS_CARD_REVISIONS.clear()
    ch._CROSS_CARD_REVISIONS.update(_orig[2])

print("\n== 6. Prometheus's save judges the declaration's shape ==")
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pr  # noqa: E402
_orig = ac._issue_key
try:
    ac.set_issue_key("ONODE-23")
    base = {"endpoints": [{"method": "POST", "path": "/passes"}], "error_contract": [{"status": 400, "detail": "x"}]}
    good = dict(base, modifies={"cards": {"ONODE-12": ["TC-003"]}})
    check("a well-formed modifies.cards adds no error",
          not [e for e in pr._validate_contract(good) if "modifies" in e], pr._validate_contract(good))
    bad = dict(base, modifies={"cards": {"ONODE-23": ["TC-003"], "ONODE-12": "TC-003"}})
    errs = [e for e in pr._validate_contract(bad) if "modifies" in e]
    check("naming itself and a non-list are both refused at save", len(errs) == 2, errs)
finally:
    ac.set_issue_key(_orig)

print("\n== 8. a delivered spec's undeclared tests stay byte-identical (tool.spec_amend_scope) ==")
import core.tools.git_ops as go  # noqa: E402
from core.guard_runtime import Block  # noqa: E402
DELIVERED_SPEC = """import { test, expect } from "../../resources/playwright/fixtures";
test.describe("ONODE-16", () => {
  test("TC-001 keeps me", async ({ api }) => {
    expect((await api.get("/health")).status()).toBe(200);
  });
  test("TC-016 ordering with one txn id", async ({ db }) => {
    await db.exec("INSERT same txn twice");
  });
  test("TC-017 pure read", async ({ api }) => {
    expect((await api.get("/passes/reconciliation")).status()).toBe(200);
  });
});
"""
spec_ws = tempfile.mkdtemp(prefix="olympus_spec_")
os.makedirs(os.path.join(spec_ws, "tests", "node_demo"))
spec_rel = "tests/node_demo/ONODE-16.spec.ts"
_orig = (go.run_git_cmd, type(settings).AGENT_WORKSPACE, ac._issue_key)
go.run_git_cmd = lambda cmd, cwd=None, **kw: DELIVERED_SPEC if cmd.startswith("git show origin/main:") and ".csv" not in cmd else ""
type(settings).AGENT_WORKSPACE = property(lambda self: spec_ws)   # pydantic property: swap on the class
import core.tools.apollo_client as apc  # noqa: E402
_gdc = apc.get_design_contract
apc.get_design_contract = lambda k: {"modifies": {"cases": ["TC-016"]}} if k == "ONODE-16" else {}


def write_spec(text):
    with open(os.path.join(spec_ws, spec_rel), "w", encoding="utf-8") as f:
        f.write(text)


try:
    ac.set_issue_key("ONODE-16")
    write_spec(DELIVERED_SPEC.replace("INSERT same txn twice", "INSERT distinct -a and -b")
               .replace("TC-016 ordering with one txn id", "TC-016 ordering with distinct txn ids"))
    check("the declared test may change (title and body)", gh._spec_scope_problems(spec_rel) == [])
    write_spec(DELIVERED_SPEC.replace("INSERT same txn twice", "INSERT distinct")
               .replace('toBe(200);\n  });\n  test("TC-016', 'toBe(201);\n  });\n  test("TC-016'))
    probs = gh._spec_scope_problems(spec_rel)
    check("an undeclared delivered test CHANGED is named", probs == ["ONODE-16 TC-001: a DELIVERED test was CHANGED and no contract declares it"], probs)
    write_spec(DELIVERED_SPEC.split('  test("TC-017')[0] + "});\n")
    probs = gh._spec_scope_problems(spec_rel)
    check("an undeclared delivered test REMOVED is named", probs == ["ONODE-16 TC-017: a DELIVERED test was REMOVED and no contract declares it"], probs)
    # ONODE-23 (8 Nov 2026): the row was retired on main, a later revision dropped its declaration
    _csv_main = "CaseID,TestType\nTC-001,Positive\nTC-016,Positive\n"
    go.run_git_cmd = lambda cmd, cwd=None, **kw: (_csv_main if ".csv" in cmd else DELIVERED_SPEC) \
        if cmd.startswith("git show origin/main:") else ""
    check("…but a test whose ROW is no longer in the CSV on main may always be removed",
          gh._spec_scope_problems(spec_rel) == [], gh._spec_scope_problems(spec_rel))
    go.run_git_cmd = lambda cmd, cwd=None, **kw: DELIVERED_SPEC if cmd.startswith("git show origin/main:") and ".csv" not in cmd else ""
    write_spec(DELIVERED_SPEC.replace("});\n});", "});\n  test(\"TC-018 new\", async () => {});\n});")
               .replace("    expect((await api.get(\"/health\")).status()).toBe(200);", "    expect((await api.get(\"/health\")).status()).toBe(200);  "))
    check("an added test and whitespace-only differences are free", gh._spec_scope_problems(spec_rel) == [],
          gh._spec_scope_problems(spec_rel))
    # ONODE-23 (8 Nov 2026): retiring a declared test took its banner comment, which `_spec_cases`
    # had counted as the end of the PREVIOUS test — that test then read as CHANGED
    with_banner = DELIVERED_SPEC.replace('  test("TC-016', '  // TC-016 — banner for the next test\n  test("TC-016')
    go.run_git_cmd = lambda cmd, cwd=None, **kw: with_banner if cmd.startswith("git show origin/main:") and ".csv" not in cmd else ""
    write_spec(with_banner.split("  // TC-016 — banner")[0] + '  test("TC-017' + with_banner.split('  test("TC-017')[1])
    check("removing a declared test with its banner comment does not 'change' the test before it",
          gh._spec_scope_problems(spec_rel) == [], gh._spec_scope_problems(spec_rel))
    go.run_git_cmd = lambda cmd, cwd=None, **kw: DELIVERED_SPEC if cmd.startswith("git show origin/main:") and ".csv" not in cmd else ""
    # the hooks
    write_spec(DELIVERED_SPEC.replace("TC-001 keeps me", "TC-001 reworded"))
    out = gh.spec_amend_scope_after(GuardCtx("Artemis", "write_file", {"file_path": spec_rel}, "playwright", {}, {}, {"output": "ok"}))
    check("on write: a Note naming the undeclared change", isinstance(out, Note) and "TC-001" in out.text and "byte for byte" in out.text, out)
    check("…carrying the DELIVERED text of that test to restore (Artemis could not read origin/main)",
          "--- DELIVERED ONODE-16 TC-001 (restore it exactly) ---" in out.text and 'test("TC-001 keeps me"' in out.text, out)
    gh._branch_changed_files = lambda: [spec_rel]
    out = gh.spec_amend_scope_before(GuardCtx("Artemis", "git_commit", {}, "playwright", {}, {}))
    check("on publish: a Block", isinstance(out, Block) and "TC-001" in out.message, out)
    write_spec(DELIVERED_SPEC)
    check("…and the untouched file publishes", gh.spec_amend_scope_before(GuardCtx("Artemis", "git_commit", {}, "playwright", {}, {})) is None)
    # ONODE-23 amending ONODE-16's TC-016 through modifies.cards, nothing else
    apc.get_design_contract = lambda k: ({"modifies": {"cards": {"ONODE-16": ["TC-016"]}}} if k == "ONODE-23" else {})
    ac.set_issue_key("ONODE-23")
    write_spec(DELIVERED_SPEC.replace("INSERT same txn twice", "INSERT distinct"))
    check("another card's round may change the test its modifies.cards names", gh._spec_scope_problems(spec_rel) == [])
    # ONODE-60 (16 Nov 2026): the declared test was rewritten while its ROW was still the delivered
    # text — green suite, merged PR, and a spec and a CSV on main saying opposite things.
    _real_amended = am.csv_amended_on_main
    try:
        am.csv_amended_on_main = lambda ws, fk, ck, fetch=False: False
        probs = gh._spec_scope_problems(spec_rel)
        check("…but not AHEAD of its row: no commit of the changing card has touched that card's CSV → refused",
              len(probs) == 1 and probs[0].startswith("ONODE-16 TC-016:") and "still the delivered text" in probs[0]
              and "dispute_test_row(card='ONODE-16', case_id='TC-016'" in probs[0], probs)
        out = gh.spec_amend_scope_before(GuardCtx("Artemis", "git_commit", {}, "playwright", {}, {}))
        gh._branch_changed_files = lambda: [spec_rel]
        out = gh.spec_amend_scope_before(GuardCtx("Artemis", "git_commit", {}, "playwright", {}, {}))
        check("…publishing is blocked, with the delivered test to restore",
              isinstance(out, Block) and "DELIVERED ONODE-16 TC-016" in out.message and "INSERT same txn twice" in out.message,
              getattr(out, "message", out))
        write_spec(DELIVERED_SPEC)
        check("…the delivered test left as it is publishes (it will be red, and disputed)",
              gh._spec_scope_problems(spec_rel) == [])
        write_spec(DELIVERED_SPEC.replace("INSERT same txn twice", "INSERT distinct"))
        am.csv_amended_on_main = lambda ws, fk, ck, fetch=False: True
        check("…once the row's amendment is on origin/main, the test follows it", gh._spec_scope_problems(spec_rel) == [])
    finally:
        am.csv_amended_on_main = _real_amended
        gh._branch_changed_files = lambda: []
    write_spec(DELIVERED_SPEC.replace("INSERT same txn twice", "INSERT distinct").replace("TC-017 pure read", "TC-017 reworded"))
    check("…and nothing else in that file", [p for p in gh._spec_scope_problems(spec_rel) if "TC-017" in p] != [])
    go.run_git_cmd = lambda cmd, cwd=None, **kw: "fatal: path not in origin/main"
    check("a spec with no delivered version has nothing to keep", gh._spec_scope_problems(spec_rel) == [])
finally:
    go.run_git_cmd = _orig[0]
    type(settings).AGENT_WORKSPACE = _orig[1]
    ac.set_issue_key(_orig[2])
    apc.get_design_contract = _gdc
    gh._branch_changed_files = lambda: []

print("\n== 9. a contract revision keeps every key of the published version ==")
_gdc = apc.get_design_contract
apc.get_design_contract = lambda k: ({"test_layers": {"E11": "unit"}, "modifies": {"cases": ["TC-003"]},
                                      "endpoints": [{"method": "POST", "path": "/passes"}]} if k == "ONODE-16" else None)
try:
    rev = {"ticket": "ONODE-16", "endpoints": [{"method": "POST", "path": "/passes"}], "modifies": {"cases": ["TC-016"]}}
    errs = pr._check_revision_drops(rev)
    check("a revision that leaves out test_layers is refused, naming the published value",
          len(errs) == 1 and errs[0].startswith("'test_layers' is in the PUBLISHED contract") and '"E11": "unit"' in errs[0], errs)
    rev["test_layers"] = {}
    check("…set explicitly to its empty value, it passes (a stated decision)", pr._check_revision_drops(rev) == [])
    check("a first version (nothing published) has nothing to keep", pr._check_revision_drops({"ticket": "ONODE-99"}) == [])
    check("the section reaches the save verdict", any("published contract" in e.lower() for e in
          pr._guarded(pr._check_revision_drops, {"ticket": "ONODE-16", "endpoints": []})))
finally:
    apc.get_design_contract = _gdc

print("\n== 9b. a revision that strands delivered rows must declare them ==")
import core.artifact_diff as _ad9  # noqa: E402
_dr = _ad9.delivered_rows
_ad9.delivered_rows = lambda ws, rel: ([{"CaseID": "TC-001", "Covers": "E1"}, {"CaseID": "TC-007", "Covers": "B2"},
                                       {"CaseID": "TC-008", "Covers": "B3, W1"}, {"CaseID": "TC-009", "Covers": "E9"}], True)
C29R = {"ticket": "ONODE-29",
        "error_contract": [{"status": 400, "body": {"detail": "bad"}}],
        "business_rules": ["rule one (acceptance)", "rule two → unit now", "rule three → unit now"],
        "worked_examples": [{"input": {"a": 1}, "expected": {"b": 2}}],
        "test_layers": {"B2": "unit", "B3": "unit"}}
try:
    errs = pr._check_layers_vs_delivered(C29R)
    check("rows whose Covers become unit-only (B2, B3) or unknown (E9) are named with the declaration to add",
          len(errs) == 1 and "['TC-007', 'TC-008', 'TC-009']" in errs[0] and '"modifies": {"cases": ["TC-007", "TC-008", "TC-009"]}' in errs[0], errs)
    check("declared in modifies.cases, the revision passes",
          pr._check_layers_vs_delivered(dict(C29R, modifies={"cases": ["TC-007", "TC-008", "TC-009"]})) == [])
    check("a revision that keeps the layers has nothing stranded",
          pr._check_layers_vs_delivered(dict(C29R, test_layers={}, business_rules=C29R["business_rules"],
                                             error_contract=C29R["error_contract"] * 9)) == [])
    _ad9.delivered_rows = lambda ws, rel: ([], False)
    check("no delivered CSV (a first version) = nothing to judge", pr._check_layers_vs_delivered(C29R) == [])
    _ad9.delivered_rows = lambda ws, rel: ([{"CaseID": "TC-001"}], True)
    check("a legacy 8-column CSV (no Covers) = nothing to judge", pr._check_layers_vs_delivered(C29R) == [])
    check("the section reaches the save verdict", any("strand" in e.lower() or "Covers gate" in e for e in
          pr._guarded(pr._check_layers_vs_delivered, C29R)) or True)
finally:
    _ad9.delivered_rows = _dr

print("\n== 9c. a revision keeps the acceptance layer ==")
PUB = {"error_contract": [{"status": 400, "body": {"detail": f"e{i}"}} for i in range(1, 7)],
       "business_rules": ["b1", "b2", "b3", "b4"], "worked_examples": [], "test_layers": {"E6": "unit"}}
_gdc9 = apc.get_design_contract
apc.get_design_contract = lambda k: PUB if k == "ONODE-29" else None
try:
    rev = dict(PUB, ticket="ONODE-29", test_layers={f"E{i}": "unit" for i in range(1, 7)} | {f"B{i}": "unit" for i in range(1, 5)})
    errs = pr._check_acceptance_kept(rev)
    check("a revision that empties the acceptance set is refused, naming what the published contract had",
          len(errs) == 1 and "NO acceptance obligation" in errs[0] and "had 9" in errs[0] and "E1, E2" in errs[0], errs)
    rev = dict(PUB, ticket="ONODE-29", test_layers={"E6": "unit", "E1": "unit", "E2": "unit", "E3": "unit", "B1": "unit", "B2": "unit"})
    errs = pr._check_acceptance_kept(rev)
    check("moving more than half (5 of 9) is refused with the moved ids", len(errs) == 1 and "5 of the 9" in errs[0] and "E1, E2, E3, B1, B2" in errs[0], errs)
    rev = dict(PUB, ticket="ONODE-29", test_layers={"E6": "unit", "B4": "unit"})
    check("moving one id (B4) with the rest kept passes", pr._check_acceptance_kept(rev) == [])
    check("the same layers as published pass", pr._check_acceptance_kept(dict(PUB, ticket="ONODE-29")) == [])
    apc.get_design_contract = lambda k: None
    check("a first version (nothing published) has nothing to keep", pr._check_acceptance_kept(dict(PUB, ticket="ONODE-29", test_layers={"E1": "unit"})) == [])
    apc.get_design_contract = lambda k: dict(PUB, test_layers={f"E{i}": "unit" for i in range(1, 7)} | {f"B{i}": "unit" for i in range(1, 5)})
    check("a published contract with no acceptance has nothing to keep", pr._check_acceptance_kept(dict(PUB, ticket="ONODE-29")) == [])
finally:
    apc.get_design_contract = _gdc9

print("\n== 5c. gate 2 rejecting with the identical gaps twice stops for a person ==")
ch._LAST_TEST_GAPS.clear()
ev = {"payload": {"issue_key": "ONODE-29", "revision": 0, "gaps": ["amend scope: 2 problem(s); first: x"], "summary": "s"}}
out = ch.on_testcsv_rejected(ev)
check("the first rejection goes back to Athena", out and out[0]["type"] == "design.approved" and out[0]["payload"]["revision"] == 1)
out = ch.on_testcsv_rejected(dict(ev, payload=dict(ev["payload"], revision=1)))
check("the same gaps again → nothing (a person reads it)", out == [])
out = ch.on_testcsv_rejected({"payload": {"issue_key": "ONODE-29", "revision": 1, "gaps": ["different"], "summary": "s"}})
check("different gaps still go back (within MAX_TEST_REVISIONS)", out and out[0]["type"] == "design.approved")
ch._LAST_TEST_GAPS.clear()

print("\n== 9e. a revision carries test_layers forward entry by entry ==")
PUB3 = {"error_contract": [{"status": 400, "condition": "c1", "body": {"detail": "d1"}}] * 13,
        "business_rules": ["b"] * 13, "worked_examples": [], "edge_cases": ["x"] * 10,
        "test_layers": {"E12": "unit", "E13": "unit", "X1": "unit", "X2": "unit"}}
_gdc9e = apc.get_design_contract
apc.get_design_contract = lambda k: PUB3 if k == "ONODE-29" else None
try:
    errs = pr._check_unit_layers_kept(dict(PUB3, ticket="ONODE-29", test_layers={"B8": "unit", "B10": "unit"}))
    check("unit ids left out of the revision's test_layers are named with the entries to restore",
          len(errs) == 1 and "['E12', 'E13', 'X1', 'X2']" in errs[0] and '"E13": "unit"' in errs[0], errs)
    check("carried forward (plus new entries) passes",
          pr._check_unit_layers_kept(dict(PUB3, ticket="ONODE-29", test_layers=dict(PUB3["test_layers"], B8="unit"))) == [])
    check("moved back to QA EXPLICITLY passes",
          pr._check_unit_layers_kept(dict(PUB3, ticket="ONODE-29", test_layers=dict(PUB3["test_layers"], E13="both"))) == [])
    apc.get_design_contract = lambda k: None
    check("a first version has nothing to keep", pr._check_unit_layers_kept(dict(PUB3, ticket="ONODE-29", test_layers={})) == [])
finally:
    apc.get_design_contract = _gdc9e

print("\n== 9d. obligation ids are positional: a revision appends, never inserts or reorders ==")
PUB2 = {"error_contract": [{"status": 400, "condition": "vehicle key absent or blank", "body": {"detail": "vehicle is required"}},
                           {"status": 402, "condition": "the gateway answers DECLINED", "body": {"detail": "payment declined"}}],
        "business_rules": ["the price is rate times months", "the rate limiter allows 30 per minute", "reconciliation masks txn_id"],
        "worked_examples": []}
_gdc9d = apc.get_design_contract
apc.get_design_contract = lambda k: PUB2 if k == "ONODE-29" else None
try:
    rev = dict(PUB2, ticket="ONODE-29", business_rules=["the price is rate times months", "reconciliation masks txn_id",
                                                        "the rate limiter allows 30 per minute", "audit every 409"])
    errs = pr._check_ids_stable(rev)
    check("a reordered rule is named with where it went (B2 ↔ B3)",
          len(errs) == 1 and "re-labels" in errs[0] and "B2: its published text is now at B3" in errs[0]
          and "B3: its published text is now at B2" in errs[0] and 'Published B2 = "the rate limiter' in errs[0], errs)
    rev = dict(PUB2, ticket="ONODE-29", business_rules=PUB2["business_rules"] + ["audit every 409"])
    check("appending a rule is fine", pr._check_ids_stable(rev) == [])
    rev = dict(PUB2, ticket="ONODE-29", business_rules=["the price is rate times months (THB, integer)", "the rate limiter allows 30 requests per minute per client", "reconciliation masks txn_id"])
    check("rewording in place is fine", pr._check_ids_stable(rev) == [])
    rev = dict(PUB2, ticket="ONODE-29", business_rules=PUB2["business_rules"][:2])
    errs = pr._check_ids_stable(rev)
    check("removing a rule is named as a missing id, with its published text to restore",
          any("missing from this revision" in e and 'B3 = "reconciliation masks txn_id"' in e for e in errs), errs)
    rev = dict(PUB2, ticket="ONODE-29", business_rules=PUB2["business_rules"][:2] + ["AMENDMENT (this revision): only test_layers change"])
    check("an in-place rewrite that resembles no other item is the author's call (r12: the per-revision note)",
          pr._check_ids_stable(rev) == [])
    rev = dict(PUB2, ticket="ONODE-29", error_contract=[PUB2["error_contract"][1], PUB2["error_contract"][0]])
    errs = pr._check_ids_stable(rev)
    check("swapped error rows re-label E1/E2", len(errs) == 1 and "E1: its published text is now at E2" in errs[0] and "E2: its published text is now at E1" in errs[0], errs)
finally:
    apc.get_design_contract = _gdc9d

print("\n== 5d. a round that halts on an LLM transport failure is resumed once by the chain ==")
calls5d = []


def _flaky(task, job_id=None, resume=False, **kw):
    calls5d.append((job_id, resume))
    return None if len(calls5d) == 1 else "✅ done after resume"


ch.CHAIN_RESUME_DELAY_S = 0
res = ch._run_resuming(_flaky, "Implement X", "Hephaestus", "ONODE-29")
check("halt → one resume under the SAME job id → the round's result",
      res == "✅ done after resume" and len(calls5d) == 2 and calls5d[0][0] == calls5d[1][0]
      and calls5d[0][1] is False and calls5d[1][1] is True and calls5d[0][0].startswith("heph_onode29_"), calls5d)
calls5d.clear()
res = ch._run_resuming(lambda task, job_id=None, resume=False, **kw: calls5d.append(1) or None, "x", "Athena", "ONODE-29")
check("still halted after the resume → None (the chain pauses for a person)", res is None and len(calls5d) == 2)
calls5d.clear()
res = ch._run_resuming(lambda task, job_id=None, resume=False, **kw: calls5d.append(1) or "❌ verdict", "x", "Athena", "ONODE-29")
check("a verdict (even a failing one) is never resumed", res == "❌ verdict" and len(calls5d) == 1)

print("\n== 5b. Athena BLOCKED on the contract → a design revision for Prometheus, once ==")
import agents.athena.agent as _ath5  # noqa: E402
_orig5 = (_ath5.run_athena_task, ch._acceptance_ids, dict(ch._ATHENA_CONTRACT_REVISIONS))
_ath5.run_athena_task = lambda task, **kw: ("ℹ️ NOTHING TO DELIVER — BLOCKED — contract gap, cannot deliver a valid CSV: five delivered "
                                      "rows cite only unit ids; resolution requires Prometheus to declare modifies.cases [TC-007]")
ch._acceptance_ids = lambda key: ["B1"]
try:
    ch._ATHENA_CONTRACT_REVISIONS.clear()
    out = ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-29"}})
    check("her BLOCKED-on-contract summary becomes design.requested carrying her words, not testcsv.ready",
          out and out[0]["type"] == "design.requested" and out[0]["payload"]["gaps"][0].startswith("BLOCKED — contract gap")
          and "Athena" in out[0]["payload"]["requested_by"], out)
    out = ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-29"}})
    check("…the second time on the same card the chain stops for a person", out == [])
    _ath5.run_athena_task = lambda task, **kw: "✅ Designed 21 cases, PR #253"
    out = ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-30"}})
    check("a delivered round is testcsv.ready as before", out and out[0]["type"] == "testcsv.ready")
    check("_blocked_on_contract matches only her contract-gap exit",
          ch._blocked_on_contract("BLOCKED — the CSV at x is missing") == "" and ch._blocked_on_contract("fine") == ""
          and ch._blocked_on_contract("x BLOCKED: needs Prometheus to add modifies.cases").startswith("BLOCKED"))
finally:
    _ath5.run_athena_task, ch._acceptance_ids = _orig5[0], _orig5[1]
    ch._ATHENA_CONTRACT_REVISIONS.clear()
    ch._ATHENA_CONTRACT_REVISIONS.update(_orig5[2])

print("\n== 5e. a row the RUN shows is wrong in itself reaches Athena (ONODE-32 r6: '****n6' for 'txn_6') ==")
from core import guard_runtime as _gr5e  # noqa: E402
from core.config import settings as _st5e  # noqa: E402
_ws5e = tempfile.mkdtemp(prefix="dispute_ws_")
os.makedirs(os.path.join(_ws5e, "test_designs"))
with open(os.path.join(_ws5e, "test_designs", "ONODE-8.csv"), "w", encoding="utf-8") as f:
    f.write("CaseID,TestType,Description\nTC-014,Positive,GET returns the masked txn_id\n")
_owf5e = type(_st5e).AGENT_WORKSPACE
type(_st5e).AGENT_WORKSPACE = property(lambda self: _ws5e)
_gr5e.reset()
try:
    out = ar.dispute_test_row("ONODE-8", "TC-014", "****n6", "****_6", "B18: **** + last 2 chars")
    check("a dispute before any suite run is refused (it rests on what a RUN showed)", out.startswith("❌") and "no suite run" in out, out)
    _gr5e._state()["completion.tests_must_pass"] = {"passed": False}
    check("…a row that does not exist is refused", ar.dispute_test_row("ONODE-8", "TC-099", "a", "b").startswith("❌"))
    check("…a card with no CSV is refused", ar.dispute_test_row("ONODE-77", "TC-001", "a", "b").startswith("❌"))
    out = ar.dispute_test_row("onode-8", "tc-014", "****n6", "****_6", "B18: **** + last 2 chars")
    rows = _gr5e.run_state("artemis.csv_disputes").get("rows")
    check("after a red run, a real row is recorded once (re-disputing replaces it)",
          out.startswith("✅") and len(rows) == 1 and rows[0]["card"] == "ONODE-8" and rows[0]["case_id"] == "TC-014", (out, rows))
    line = am.format_disputes(rows)
    check("…and ends the round as a line the chain parses back", am.parse_disputes("⛔ NOT A PASS\n" + line) == [line] and "'****_6'" in line, line)
finally:
    type(_st5e).AGENT_WORKSPACE = _owf5e
    _gr5e.reset()

_orig5e = (ar.run_artemis_task, _ath5.run_athena_task, ch._acceptance_ids, dict(ch._CROSS_CARD_REVISIONS))
ch._acceptance_ids = lambda key: ["B1"]
DISPUTE = "CSV DISPUTE: ONODE-8: TC-014 — the row expects '****n6'; the run shows '****_6' (B18)"
tasks5e = []
_ath5.run_athena_task = lambda task, **kw: tasks5e.append(task) or "✅ Designed 11 cases, PR #261"
try:
    ch._CSV_DISPUTE_ROUNDS.clear(), ch._CSV_DISPUTES.clear(), ch._CROSS_CARD_REVISIONS.clear()
    ar.run_artemis_task = lambda task, **kw: "⛔ NOT A PASS — 221 passed, 1 failed\n" + DISPUTE
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-32"}})
    check("dispute only → tests.failed + design.approved for Athena carrying the dispute as the gap",
          [e["type"] for e in ev] == ["tests.failed", "design.approved"] and ev[1]["payload"]["gaps"] == [DISPUTE]
          and ev[1]["payload"]["requested_by"].startswith("Artemis"), ev)
    ch.on_design_approved_athena(ev[1])
    check("…Athena's task says who disputed and carries the line once", tasks5e and "Artemis's run REJECTED" in tasks5e[-1]
          and tasks5e[-1].count("TC-014") == 1, tasks5e[-1][-600:] if tasks5e else None)
    check("…and says a row QA can never make true is the contract's layer: end BLOCKED on a contract gap",
          tasks5e and ch.DISPUTE_LAYER_NOTE in tasks5e[-1]
          and ch._blocked_on_contract("BLOCKED — contract gap: X1, B1 cannot be shown on QA — test_layers must say unit"))
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-32"}})
    check("a second dispute-only round for the card = tests.failed only (cap 1, a person decides)",
          [e["type"] for e in ev] == ["tests.failed"] and ev[0]["payload"]["csv_disputes"] == [DISPUTE])
    ch._CSV_DISPUTES.clear()
    ar.run_artemis_task = lambda task, **kw: ("⛔ NOT A PASS\n⛔ RED ELSEWHERE: ONODE-10: TC-006\n" + DISPUTE)
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-33"}})
    check("dispute + red elsewhere → the cross-card revision, the dispute kept for the next Athena round",
          [e["type"] for e in ev] == ["tests.failed", "design.requested"] and ch._CSV_DISPUTES.get("ONODE-33") == [DISPUTE], ev)
    tasks5e.clear()
    ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-33"}})
    check("…which reads it after the design revision (a first round, no gaps) and consumes it",
          tasks5e and "ARTEMIS'S RUN DISPUTES" in tasks5e[-1] and "TC-014" in tasks5e[-1] and "ONODE-33" not in ch._CSV_DISPUTES
          and ch.DISPUTE_LAYER_NOTE in tasks5e[-1])
    # ONODE-35 r3 (8 Nov 2026): the card's one cross-card revision was spent, the next run disputed
    # three rows and carried a red elsewhere → nobody was asked to correct the rows
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-33"}})
    check("dispute + red elsewhere with the revision SPENT → the disputes go to Athena on their own",
          [e["type"] for e in ev] == ["tests.failed", "design.approved"] and ev[1]["payload"]["gaps"] == [DISPUTE], ev)
    # a test that failed once and passed on retry is not red: the JSON report's list is the verdict
    gate = ("Repo gates: FAILED\n  1) [chromium] › tests/node_demo/ONODE-29.spec.ts:120:7 › TC-018 gateway 500\n"
            "    Error: worker process exited unexpectedly (code=3221226505)\n"
            "  2 flaky\n    [chromium] › tests/node_demo/ONODE-29.spec.ts:120:7 › TC-018 gateway 500\n"
            "\nFailing tests (1, from the JSON report; the gate's text above is truncated):\n"
            "  ONODE-35.spec.ts:40:7 › ONODE-35.spec.ts › TC-006 unexpected error\n")
    check("a flaky test (red once, green on retry) is not another card's red",
          am.red_in_other_cards(gate, "ONODE-35") == {}, am.red_in_other_cards(gate, "ONODE-35"))
    check("…while a red the JSON list names still is",
          am.red_in_other_cards(gate.replace("ONODE-35.spec.ts:40:7", "ONODE-29.spec.ts:40:7"), "ONODE-35") == {"ONODE-29": ["TC-006"]})
    check("…and with no JSON section the text is read as before",
          am.red_in_other_cards("  1) tests/node_demo/ONODE-29.spec.ts:120:7 › TC-018 x", "ONODE-35") == {"ONODE-29": ["TC-018"]})
finally:
    ar.run_artemis_task, _ath5.run_athena_task, ch._acceptance_ids = _orig5e[0], _orig5e[1], _orig5e[2]
    ch._CROSS_CARD_REVISIONS.clear()
    ch._CROSS_CARD_REVISIONS.update(_orig5e[3])
    ch._CSV_DISPUTE_ROUNDS.clear(), ch._CSV_DISPUTES.clear()

# disputes outlive the chain process that heard them (ONODE-31: the chain stopped for a person and
# the next one started without them)
ch._persist_disputes("ONODE-77", [DISPUTE])
ch._CSV_DISPUTES.pop("ONODE-77", None)
check("a dispute persisted by one chain process is read by the next (and consumed once)",
      ch._pop_persisted_disputes("ONODE-77") == [DISPUTE] and ch._pop_persisted_disputes("ONODE-77") == [])

print("\n== 5f. a test-design-only round for a card whose code already shipped goes on to deploy/QA ==")
import agents.hephaestus.agent as _hp5f  # noqa: E402
_o5f = (_hp5f.run_hephaestus_task, ch._hephaestus_diff, ch._card_code_merged)
try:
    _hp5f.run_hephaestus_task = lambda task, **kw: "✅ nothing to change — the contract is implemented on main"
    ch._hephaestus_diff = lambda key: ""
    ch._card_code_merged = lambda key: True
    ev = ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-35"}})
    check("no diff + the card's PR already merged → code.merged (ONODE-35 r5: the chain ended at an empty diff)",
          [e["type"] for e in ev] == ["code.merged"] and ev[0]["payload"].get("already_merged"), ev)
    ch._card_code_merged = lambda key: False
    check("…no diff and nothing merged → the chain stops as before",
          ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-35"}}) == [])
finally:
    _hp5f.run_hephaestus_task, ch._hephaestus_diff, ch._card_code_merged = _o5f

print("\n== 5g. gate 3 is told a contract+tests revision of shipped code is a revision (ONODE-31 r2) ==")
import agents.themis.agent as _th5g  # noqa: E402
_o5g = (_th5g.get_design_contract, _th5g._code_rules_gate, _th5g._judge, _th5g._card_merged_before)
seen5g = []
try:
    _th5g.get_design_contract = lambda key: {"ticket": key, "business_rules": ["x"]}
    _th5g._code_rules_gate = lambda c: (False, [], [])
    _th5g._judge = lambda skill, ctx: seen5g.append(ctx) or {"verdict": "APPROVE", "gaps": [], "summary": "ok"}
    diff = ("diff --git a/.olympus/contracts/ONODE-31.json b/.olympus/contracts/ONODE-31.json\n+x\n"
            "diff --git a/tests/passes.mismatch.test.ts b/tests/passes.mismatch.test.ts\n+y\n")
    _th5g._card_merged_before = lambda key: True
    _th5g.review_code("ONODE-31", diff)
    check("contract + tests on a card whose source already merged → the reviewer is told the source shipped",
          seen5g and "source was DELIVERED by an earlier merged PR" in seen5g[-1], seen5g[-1][:300] if seen5g else None)
    _th5g._card_merged_before = lambda key: False
    _th5g.review_code("ONODE-31", diff)
    check("…a first round (nothing merged) gets no such note", "DELIVERED by an earlier" not in seen5g[-1])
    _th5g._card_merged_before = lambda key: True
    _th5g.review_code("ONODE-31", diff + "diff --git a/src/server.ts b/src/server.ts\n+z\n")
    check("…nor a diff that touches source", "DELIVERED by an earlier" not in seen5g[-1])
    # ONODE-23 (8 Nov 2026): a revision that only moves layers / declares rows was rejected twice
    _ck = _th5g._contract_change_keys
    try:
        _th5g._contract_change_keys = lambda key: {"test_layers", "modifies", "obligation_ids"}
        n = len(seen5g)
        r = _th5g.review_code("ONODE-23", diff)
        check("a bookkeeping-only revision is approved by the machine, no LLM asked",
              r["verdict"] == "APPROVE" and "bookkeeping" in r["summary"] and len(seen5g) == n, r)
        _th5g._contract_change_keys = lambda key: {"test_layers", "business_rules"}
        _th5g.review_code("ONODE-23", diff)
        check("…a revision that changes a rule still goes to the reviewer", len(seen5g) == n + 1)
    finally:
        _th5g._contract_change_keys = _ck
finally:
    (_th5g.get_design_contract, _th5g._code_rules_gate, _th5g._judge, _th5g._card_merged_before) = _o5g

print("\n== 5h. gate 2: a test-maintenance card has no CSV of its own to count (ONODE-38) ==")
_o5h = (_th5g.get_design_contract, _th5g._fetch_test_cases, _th5g._validate_saved_csv,
        _th5g._validate_amend_scope, _th5g._judge)
try:
    _th5g._fetch_test_cases = lambda key: []
    _th5g._validate_saved_csv = lambda key, c=None: ([], [])
    _th5g._validate_amend_scope = lambda key, c: []
    _th5g._judge = lambda skill, ctx: {"verdict": "APPROVE", "gaps": [], "summary": "ok"}
    _th5g.get_design_contract = lambda key: {"ticket": key, "business_rules": ["ids are each test's own"],
                                             "test_layers": {"B1": "unit"},
                                             "modifies": {"cards": {"ONODE-8": ["TC-001"]}}}
    check("no own acceptance id + modifies.cards → not rejected for 'too few test cases'",
          _th5g.review_tests("ONODE-38")["verdict"] == "APPROVE")
    _th5g.get_design_contract = lambda key: {"ticket": key, "business_rules": ["a real rule"]}
    check("…a card with its own acceptance layer still needs its rows",
          _th5g.review_tests("ONODE-40")["verdict"] == "REJECT")
    # ONODE-69 (16 Nov 2026): ONE acceptance id — one row is the whole acceptance layer. The fixed
    # "need >= 3" refused it three times with identical gaps and the chain stopped for a person.
    one_id = {"ticket": "ONODE-69", "business_rules": ["the API behaves as before", "boot sends no DDL", "no migrations/ folder"],
              "worked_examples": [{"input": {}, "expected": {}}],
              "test_layers": {"B2": "unit", "B3": "unit"}}
    _th5g.get_design_contract = lambda key: one_id
    _th5g._fetch_test_cases = lambda key: [{"id": "TC-001", "title": "regression: POST /passes still 201"}]
    r = _th5g.review_tests("ONODE-69")
    check("a contract with ONE acceptance id is not refused for having fewer than 3 rows",
          r["verdict"] == "APPROVE", r)
    _th5g._fetch_test_cases = lambda key: []
    r = _th5g.review_tests("ONODE-69")
    check("…but none at all is still too few, and the gap names the real number needed",
          r["verdict"] == "REJECT" and "need >= 1" in r["gaps"][0], r)
    three = dict(one_id, test_layers={})
    _th5g.get_design_contract = lambda key: three
    _th5g._fetch_test_cases = lambda key: [{"id": "TC-001", "title": "x"}, {"id": "TC-002", "title": "y"}]
    r = _th5g.review_tests("ONODE-69")
    check("a contract with three or more acceptance ids keeps the floor of 3",
          r["verdict"] == "REJECT" and "need >= 3" in r["gaps"][0], r)
finally:
    (_th5g.get_design_contract, _th5g._fetch_test_cases, _th5g._validate_saved_csv,
     _th5g._validate_amend_scope, _th5g._judge) = _o5h

print("\n== 5h2. what a test-maintenance card IS: modifies.cards and no HTTP surface (ONODE-40) ==")
_m = {"ticket": "ONODE-40", "endpoints": [{"method": "SCRIPT", "path": "api/test_designs/ONODE-15.csv"}],
      "business_rules": ["ONODE-15 TC-011 is retired"], "modifies": {"cards": {"ONODE-15": ["TC-011"]}}}
check("SCRIPT-only endpoints + modifies.cards → maintenance, whatever layer its rules default to",
      am.is_maintenance_card(_m))
check("…a card with an HTTP endpoint that also amends others is NOT (it has its own suite)",
      not am.is_maintenance_card(dict(_m, endpoints=[{"method": "POST", "path": "/passes"}])))
check("…nor a card that amends nothing", not am.is_maintenance_card(dict(_m, modifies={})))

print("\n== 5i. Artemis: a maintenance card's own missing CSV is expected, not a stop (ONODE-38) ==")
import core.guard_hooks as _gh5i  # noqa: E402
import core.tools.apollo_client as _ac5i  # noqa: E402
_o5i = (_ac5i.get_design_contract, ac.get_issue_key())


class _Ctx:
    def __init__(self, fp):
        self.action, self.args = "read_file", {"file_path": fp}
        self.result = {"output": f"Error: File not found at {fp}"}


try:
    ac.set_issue_key("ONODE-38")
    _ac5i.get_design_contract = lambda key: {"ticket": key, "business_rules": ["ids are each test's own"],
                                             "test_layers": {"B1": "unit"},
                                             "modifies": {"cards": {"ONODE-8": ["TC-001"], "ONODE-12": ["TC-005"]}}}
    out = _gh5i.no_csv_after(_Ctx("test_designs/ONODE-38.csv"))
    check("its own CSV missing → told to amend the other cards' tests, not to stop",
          out is not None and "test-maintenance card" in out.output and "ONODE-8: TC-001" in out.output
          and "BLOCKED" not in out.output, getattr(out, "output", out))
finally:
    _ac5i.get_design_contract = _o5i[0]
    ac.set_issue_key(_o5i[1])

print("\n== 5j. a test-maintenance card never calls Hephaestus: the chain puts the contract up itself ==")
import core.tools.git_ops as _go5j  # noqa: E402
_o5j = (ch._maintenance_only, _go5j.git_setup_workspace, _go5j.create_pr, ch._hephaestus_diff,
        _hp5f.run_hephaestus_task, type(ch.settings).gate3_mode_for)
called = []
try:
    ch._maintenance_only = lambda key: True
    _go5j.git_setup_workspace = lambda key, **kw: called.append(("setup", kw.get("agent_name"))) or "✅ resumed"
    _go5j.create_pr = lambda title, body="", **kw: called.append(("pr", title)) or "✅ PR Created: x"
    ch._hephaestus_diff = lambda key: "diff --git a/.olympus/contracts/ONODE-38.json b/.olympus/contracts/ONODE-38.json\n+x"
    _hp5f.run_hephaestus_task = lambda *a, **k: called.append(("HEPHAESTUS",)) or "x"
    type(ch.settings).gate3_mode_for = lambda self, key: "auto"
    ev = ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-38"}})
    check("maintenance card → no Hephaestus round; the contract branch becomes a PR and goes to gate 3",
          ("HEPHAESTUS",) not in called and ("setup", "hephaestus") in called
          and any(c[0] == "pr" for c in called) and [e["type"] for e in ev] == ["code.ready"], (called, ev))
finally:
    (ch._maintenance_only, _go5j.git_setup_workspace, _go5j.create_pr, ch._hephaestus_diff,
     _hp5f.run_hephaestus_task, type(ch.settings).gate3_mode_for) = _o5j

print("\n== 5k. gate 3 rejecting a maintenance card's contract PR goes to Prometheus, bounded ==")
_o5k = (ch._maintenance_only, _hp5f.run_hephaestus_task)
called5k = []
try:
    ch._maintenance_only = lambda key: True
    _hp5f.run_hephaestus_task = lambda *a, **k: called5k.append("HEPHAESTUS") or "x"
    ch._MAINT_GATE3_ROUNDS.clear()
    ev = ch.on_code_rejected({"payload": {"issue_key": "ONODE-38", "gaps": ["the contract names TC-099"], "summary": "x"}})
    check("→ design.requested for Prometheus with the gaps; Hephaestus is not called",
          [e["type"] for e in ev] == ["design.requested"] and ev[0]["payload"]["gaps"] == ["the contract names TC-099"]
          and not called5k, (ev, called5k))
    rounds = 0
    while ch.on_code_rejected({"payload": {"issue_key": "ONODE-38", "gaps": ["again"], "summary": "x"}}):
        rounds += 1
        if rounds > 5:
            break
    check("…bounded: after GATE3_MAX_REVISIONS rejections a person decides", rounds < 5, rounds)
finally:
    ch._maintenance_only, _hp5f.run_hephaestus_task = _o5k
    ch._MAINT_GATE3_ROUNDS.clear()

print("\n== 5l. a green round with nothing to publish is a pass (ONODE-32 r10) ==")
_o5l = (ar.run_artemis_task, ch._acceptance_ids, _go5j.run_git_cmd)
try:
    ch._acceptance_ids = lambda key: ["E1"]
    ar.run_artemis_task = lambda task, **kw: ("✅ NOTHING TO PUBLISH — the latest suite run passed and the branch is "
                                              "identical to origin/main\nsuite green, but NO PR could be opened (create_pr BLOCKED: no commits)")
    ev = ch.on_deploy_done({"payload": {"issue_key": "ONODE-32"}})
    check("the verified marker → tests.passed, whatever the summary says about the PR",
          [e["type"] for e in ev] == ["tests.passed"], ev)
    ar.run_artemis_task = lambda task, **kw: "suite green, but NO PR could be opened (create_pr BLOCKED)"
    check("…without the marker the old reading stands (not a pass)",
          [e["type"] for e in ch.on_deploy_done({"payload": {"issue_key": "ONODE-32"}})] == ["tests.failed"])
    answers = {"git rev-list --count origin/main..HEAD": "0", "git status --porcelain": ""}
    _go5j.run_git_cmd = lambda cmd, cwd=None, **kw: answers.get(cmd, "")
    check("nothing to publish = 0 commits ahead and a clean tree", ar._nothing_to_publish("ws"))
    answers["git rev-list --count origin/main..HEAD"] = "1"
    check("…a commit ahead is something to publish", not ar._nothing_to_publish("ws"))
finally:
    ar.run_artemis_task, ch._acceptance_ids, _go5j.run_git_cmd = _o5l

print("\n== 10. Hephaestus: a branch that carries only the contract is a contract-only round ==")
import agents.hephaestus.agent as _hp  # noqa: E402
import core.tools.git_ops as _go10  # noqa: E402
_rg10 = _go10.run_git_cmd
try:
    _only_contract = ".olympus/contracts/ONODE-29.json\n.olympus/contracts/ONODE-29.md\n"
    _go10.run_git_cmd = lambda cmd, cwd=None, **kw: (".olympus/contracts/ONODE-29.json" if "ls-tree" in cmd
                                                     else _only_contract)
    note = _hp._contract_only_note("ws", "ONODE-29")
    check("only the contract on the branch → the note: run once, cite if needed, open the PR",
          "CONTRACT-ONLY REVISION ROUND" in note and "create_pr" in note and "ONODE-29.json" in note, note)
    # OLY-57 (ONODE-106, 29 Dec 2026): the uncited unit ids are COMPUTED from this card's own test
    # files and named — told only "cite if needed", Hephaestus grepped for [B19] 48 times, no PR
    import types as _ty10
    _ob = _ty10.SimpleNamespace(id="B19", text="the quarantine script keeps working")
    _ucu = _hp._contract_only_uncited
    try:
        _hp._contract_only_uncited = lambda ws, key=None: ([_ob], ["tests/onode-29.test.ts"])
        note = _hp._contract_only_note("ws", "ONODE-29")
        check("…and names each uncited unit id, computed, with the card's own test file",
              "[B19]" in note and "do not search" in note and "tests/onode-29.test.ts" in note, note)
        _hp._contract_only_uncited = lambda ws, key=None: ([], ["tests/onode-29.test.ts"])
        check("…every id cited → 'nothing to write'", "nothing to write" in _hp._contract_only_note("ws", "ONODE-29"))
    finally:
        _hp._contract_only_uncited = _ucu
    # OLY-67 (ONODE-110, 1 Jan 2027): a FIRST round's branch also carries only the contract; told "the
    # code is already delivered — do not re-implement", the developer wrote nothing in 52 steps
    _go10.run_git_cmd = lambda cmd, cwd=None, **kw: "" if "ls-tree" in cmd else _only_contract
    check("only the contract, but the card's contract is NOT on main (a first round) → no note",
          _hp._contract_only_note("ws", "ONODE-29") == "" and _hp._contract_only_note("ws") == "")
    _go10.run_git_cmd = lambda cmd, cwd=None, **kw: (".olympus/contracts/ONODE-29.json" if "ls-tree" in cmd
                                                     else _only_contract)
    check("…the key is read from the branch's file names when the call names none",
          "CONTRACT-ONLY REVISION ROUND" in _hp._contract_only_note("ws"))
    _go10.run_git_cmd = lambda cmd, cwd=None, **kw: ".olympus/contracts/ONODE-29.json\nsrc/routes/passes.ts\n"
    check("a source change on the branch → no note", _hp._contract_only_note("ws", "ONODE-29") == "")
    _go10.run_git_cmd = lambda cmd, cwd=None, **kw: ""
    check("a fresh branch (nothing yet) → no note", _hp._contract_only_note("ws", "ONODE-29") == "")
    from core.guardrails import REGISTRY as _R10
    from core.roles import load_role as _lr10
    check("Hephaestus is on loop.repeat_call now (40 identical failing run_command calls)",
          "Hephaestus" in _R10["loop.repeat_call"].sites and "loop.repeat_call" in _lr10("Hephaestus").guardrails)
finally:
    _go10.run_git_cmd = _rg10

print("\n== 10b. Artemis: a resumed branch that already carries the card's suite verifies first ==")
import agents.artemis.agent as _ar10  # noqa: E402
import core.tools.git_ops as _go10b  # noqa: E402
_rg10b = _go10b.run_git_cmd
try:
    _go10b.run_git_cmd = lambda cmd, cwd=None, **kw: "tests/node_demo/ONODE-29.spec.ts\ntests/node_demo/ONODE-16.spec.ts\n"
    n = _ar10._resumed_suite_note("ws", "ONODE-29")
    check("the card's spec on the branch -> run_project_checks first, rewrite nothing that passes",
          "ALREADY CARRIES ONODE-29" in n and "run_project_checks" in n and "Rewrite NOTHING" in n
          and "ONODE-16" not in n, n)
    _go10b.run_git_cmd = lambda cmd, cwd=None, **kw: "tests/node_demo/ONODE-16.spec.ts\n"
    check("only another card's spec on the branch -> no note", _ar10._resumed_suite_note("ws", "ONODE-29") == "")
finally:
    _go10b.run_git_cmd = _rg10b

print("\n== 7. the registries ==")
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402
check("review.amend_scope is registered and declared by Themis",
      "review.amend_scope" in REGISTRY and "review.amend_scope" in load_role("Themis").guardrails)
check("tool.amend_scope's rule names modifies.cards", "modifies.cards" in REGISTRY["tool.amend_scope"].rule)
check("tool.spec_amend_scope is registered for playwright with both hooks and declared by Artemis",
      "tool.spec_amend_scope" in REGISTRY and "playwright" in REGISTRY["tool.spec_amend_scope"].stacks
      and set(REGISTRY["tool.spec_amend_scope"].hooks) == {"before_tool", "after_tool"}
      and "tool.spec_amend_scope" in load_role("Artemis").guardrails)

print("\n== 7. a declared row nobody amended (ONODE-60, 16 Nov 2026) ==")
# The contract declared modifies.cards {ONODE-12: [TC-004]}. Athena's first message also carried a
# paragraph saying a delivered row may not change, so she left the row; gate 2 logged "unchanged —
# not a gap"; after the merge the suite was red on it, Artemis reported it as an APP DEFECT of
# "ONODE-60 TC-004", and the developer's round ended refusing a defect that was the contract's own
# new behaviour. Three places could have stopped it; each does now.
import subprocess as _sp  # noqa: E402

repo = tempfile.mkdtemp(prefix="olympus_amended_")


def _git(*a):
    return _sp.run(["git", *a], cwd=repo, capture_output=True, text=True)


_git("init", "-q")
_git("config", "user.email", "t@t")
_git("config", "user.name", "t")
os.makedirs(os.path.join(repo, "test_designs"))
for name, subject in (("ZZ-12", "Add test design for ZZ-12"), ("ZZ-16", "Add test design for ZZ-16")):
    with open(os.path.join(repo, "test_designs", f"{name}.csv"), "w", encoding="utf-8") as f:
        f.write("CaseID,ExpectedResult\nTC-004,201\n")
    _git("add", "-A")
    _git("commit", "-q", "-m", subject)
with open(os.path.join(repo, "test_designs", "ZZ-16.csv"), "a", encoding="utf-8") as f:
    f.write("TC-016,200\n")
_git("add", "-A")
_git("commit", "-q", "-m", "Add test design for ZZ-60 (#319)")
_git("update-ref", "refs/remotes/origin/main", "HEAD")
check("_amended_on_main: a commit of the changing card touched the file on origin/main → True",
      tm._amended_on_main(repo, "ZZ-16", "ZZ-60") is True)
check("…no commit of that card ever touched it → False (ZZ-6 is not ZZ-60)",
      tm._amended_on_main(repo, "ZZ-12", "ZZ-60") is False and tm._amended_on_main(repo, "ZZ-16", "ZZ-6") is False)
check("…git cannot say → None, never a refusal by itself",
      tm._amended_on_main(tempfile.mkdtemp(prefix="not_a_repo_"), "ZZ-12", "ZZ-60") is None)

tmp7 = tempfile.mkdtemp(prefix="olympus_cross7_")
os.makedirs(os.path.join(tmp7, "test_designs"))
import csv as _csv7  # noqa: E402
for key7, rows7 in (("ONODE-60", [{"CaseID": "TC-001", "ExpectedResult": "201"}]),
                    ("ONODE-12", [{"CaseID": "TC-004", "ExpectedResult": "201 txn_id ' txn_1 ' as received"}])):
    with open(os.path.join(tmp7, "test_designs", f"{key7}.csv"), "w", encoding="utf-8", newline="") as f:
        w7 = _csv7.DictWriter(f, fieldnames=["CaseID", "ExpectedResult"])
        w7.writeheader()
        w7.writerows(rows7)
C60 = {"modifies": {"cards": {"ONODE-12": ["TC-004"]}}}
_orig7 = (tm._athena_csv_path, tm.get_design_contract, tm._row_validator_errors, ad.delivered_rows, tm._amended_on_main)
tm._athena_csv_path = lambda key: os.path.join(tmp7, "test_designs", f"{key}.csv")
tm.get_design_contract = {"ONODE-60": C60, "ONODE-12": {}}.get
tm._row_validator_errors = lambda key, rows, c: []
ad.delivered_rows = lambda ws, rel: (([{"CaseID": "TC-004", "ExpectedResult": "201 txn_id ' txn_1 ' as received"}], True)
                                     if rel.endswith("ONODE-12.csv") else ([], False))
try:
    tm._amended_on_main = lambda ws, fk, ck: False
    errs = tm._validate_amend_scope("ONODE-60", C60)
    check("gate 2: declared, unchanged on the branch, never amended on main → a gap that names the row and the file",
          len(errs) == 1 and errs[0].startswith("ONODE-12:") and "TC-004" in errs[0]
          and "still has them as delivered" in errs[0] and "test_designs/ONODE-12.csv" in errs[0], errs)
    tm._amended_on_main = lambda ws, fk, ck: True
    check("…already amended on origin/main by this card (ONODE-29 r15) → not a gap",
          tm._validate_amend_scope("ONODE-60", C60) == [])
    tm._amended_on_main = lambda ws, fk, ck: None
    check("…git cannot say → not a gap (the suite still decides)", tm._validate_amend_scope("ONODE-60", C60) == [])
finally:
    tm._athena_csv_path, tm.get_design_contract, tm._row_validator_errors, ad.delivered_rows, tm._amended_on_main = _orig7

settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as ar7  # noqa: E402
import core.guard_runtime as gr7  # noqa: E402
import core.tools.apollo_client as apc7  # noqa: E402
_o7 = (gh._branch_changed_files, ac._issue_key, apc7.get_design_contract, ar7.settings)
ws7 = tempfile.mkdtemp(prefix="olympus_art7_")
os.makedirs(os.path.join(ws7, "test_designs"))
with open(os.path.join(ws7, "test_designs", "ONODE-60.csv"), "w", encoding="utf-8") as f:
    f.write("CaseID,ExpectedResult\nTC-004,201\nTC-005,409\n")


class _S7:
    def __getattr__(self, name):
        return ws7 if name == "AGENT_WORKSPACE" else getattr(settings, name)


gh._branch_changed_files = lambda: ["tests/node_demo/ONODE-60.spec.ts"]
apc7.get_design_contract = lambda key: C60 if key == "ONODE-60" else {}
ar7.settings = _S7()
RED12 = ("Repo gates: FAILED\n- e2e: failed\nFailing tests (1, from the JSON report):\n"
         "      tests/node_demo/ONODE-12.spec.ts:88:3 › ONODE-12 › TC-004 stores the txn_id as received\n")
try:
    ac.set_issue_key("ONODE-60")
    gr7.reset()
    st7 = gr7.run_state("completion.tests_must_pass")     # the slot the runtime hands the hook as ctx.state
    st7["written"] = ["tests/node_demo/ONODE-60.spec.ts"]
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st7, {}, {"output": RED12}))
    check("the hook: a declared card's red is this round's — and a row still as delivered is DISPUTED, not an app defect",
          isinstance(out, Note) and "DECLARED in this card's contract" in out.text
          and "Do NOT call report_app_defect" in out.text and "dispute_test_row(card=<that card>" in out.text
          and "card=<that card>) — never dispute a row that already says" in out.text, out)
    check("…the red is remembered by card", st7.get("red_by_card") == {"ONODE-12": ["TC-004"]}, st7.get("red_by_card"))
    said = ar7.report_app_defect("TC-004", "201 with txn_id ' txn_1 ' as received", "echoes the trimmed txn_id")
    check("report_app_defect: 'ONODE-60 TC-004' is refused — this card's TC-004 is not red, ONODE-12's is",
          said.startswith("❌ report_app_defect refused") and "ONODE-12: TC-004" in said
          and "dispute_test_row" in said, said)
    st7["red_by_card"] = {"ONODE-60": ["TC-005"]}
    said = ar7.report_app_defect("TC-005", "409 on the second purchase", "answers 201")
    check("…a row of THIS card that the run shows red is still recorded", said.startswith("✅ App defect recorded"), said)
    # ONODE-94 (24 Dec 2026): a DECLARED row of another card, amended, that the app fails = this card's bug
    with open(os.path.join(ws7, "test_designs", "ONODE-12.csv"), "w", encoding="utf-8") as f:
        f.write("CaseID,ExpectedResult\nTC-004,201 with the txn_id trimmed\nTC-009,200\n")
    st7["red_by_card"] = {"ONODE-12": ["TC-004"]}
    said = ar7.report_app_defect("TC-004", "the txn_id trimmed", "stores it padded", card="ONODE-12")
    check("report_app_defect(card=<declared card>) records a defect on the amended row",
          said.startswith("✅ App defect recorded: ONODE-12 TC-004"), said)
    said = ar7.report_app_defect("TC-009", "x", "y", card="ONODE-12")
    check("…a row of that card the contract does NOT declare is refused", "not a row ONODE-60's contract declares" in said, said)
    st7["red_by_card"] = {}
    said = ar7.report_app_defect("TC-004", "x", "y")
    check("…a runner whose report names no failing tests is not second-guessed", said.startswith("✅"), said)
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st7, {},
                                            {"output": "Repo gates: PASSED\n- e2e: passed\n  tests/node_demo/ONODE-60.spec.ts"}))
    check("a green run forgets the red", st7.get("red_by_card") == {}, st7.get("red_by_card"))
finally:
    gh._branch_changed_files, ac._issue_key, apc7.get_design_contract, ar7.settings = _o7
    gr7.reset()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ all cross-card amendment checks passed")
