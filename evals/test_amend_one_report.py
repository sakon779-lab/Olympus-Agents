# -*- coding: utf-8 -*-
"""A revision round does not retype a delivered test design (agents/athena, 16 Nov 2026, OLY-47).

The record of what rounds cost put "This save rewrites test cases that were already DELIVERED"
third on ONODE: 52 tries. Reading all 32 rounds that met it:

  * in 23, Athena had re-typed the delivered file (14, 16, 21 rows "CHANGED") — nothing had
    told her the file existed until a save was refused for it;
  * in 27, the scope check came only AFTER validation refusals: she first fixed the validation
    errors of rows she was never allowed to touch, one at a time (ONODE-12: four, ONODE-23: six);
  * the refusal said "reproduce those rows EXACTLY", and retyping is how they drift — in 7, the
    same refusal came back straight after itself.

So: the first message says the file is delivered and what may change; the save reports scope and
validation in ONE refusal and puts the out-of-scope rows back as delivered in the draft; and a
round with nothing to add ends on evidence that the delivered file covers the contract.

No LLM, no git, no network.   Run: python evals/test_amend_one_report.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["OLYMPUS_COVERS"] = "enforce"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Athena"
import agents.athena.agent as at  # noqa: E402
import core.agent_context as ac  # noqa: E402
import core.artifact_diff as ad  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:900])


def row(case_id, **over):
    r = {"CaseID": case_id, "TestType": "Positive", "Description": f"Verify {case_id}",
         "PreRequisites": "Mock: None",
         "Steps": "Call POST /passes with JSON {'vehicle': 'car', 'months': 1, 'plate': 'P<dynamic_id>'}",
         "ExpectedResult": "HTTP 201 Created. JSON contains {'price': 1500}",
         "Post-Assertions": "None", "Teardown": "None"}
    r.update(over)
    return r


KEY = "ZZA-1"
DELIVERED = [row("TC-001"), row("TC-002"), row("TC-003")]
CONTRACTS = {KEY: {"ticket": KEY, "modifies": {"cases": ["TC-002"]}}}

OUT, WORK = tempfile.mkdtemp(prefix="amend_out_"), tempfile.mkdtemp(prefix="amend_ws_")


class FakeSettings:
    def __getattr__(self, name):
        if name == "TEST_DESIGN_DIR":
            return OUT
        if name == "AGENT_WORKSPACE":
            return WORK
        return getattr(settings, name)


_orig = (ad.delivered_rows, at._load_contract, at._contract_for_file, at.settings, ac._issue_key)
ad.delivered_rows = lambda ws, rel: ([dict(r) for r in DELIVERED], True) if rel.endswith(f"{KEY}.csv") else ([], False)
at._load_contract = CONTRACTS.get
at._contract_for_file = lambda filename: None        # the row validators that need a contract stay out of it
at.settings = FakeSettings()
ac.set_issue_key(KEY)
try:
    print("== 1. the first message says the file is delivered, and what may change ==")
    brief = at._delivered_brief(KEY)
    check("a card whose CSV is on origin/main is told so, with the row count and that it must not be retyped",
          "ALREADY DELIVERED" in brief and "3 rows" in brief and "Do NOT retype" in brief
          and "send only the rows you add or change" in brief, brief)
    check("…which rows the contract lets this round change, and how a delivered row leaves",
          "lets this round change: TC-002." in brief and '{"CaseID": "<id>", "retire": true}' in brief, brief)
    check("…and that an undeclared row which must change is a contract gap, not a save",
          "contract gap" in brief and "is refused" in brief, brief)
    at._load_contract = {KEY: {"ticket": KEY}}.get
    check("a contract that declares nothing: the round may only ADD",
          "you may only ADD rows" in at._delivered_brief(KEY), at._delivered_brief(KEY))
    # ONODE-60 (16 Nov 2026): "you may only ADD rows" was read as covering ONODE-12's TC-004, which
    # the contract's modifies.cards had made this round's work. The paragraph is about THIS file.
    at._load_contract = {KEY: {"ticket": KEY, "modifies": {"cards": {"ZZA-12": ["TC-004"], "ZZA-16": ["TC-016", "TC-017"]}}}}.get
    b = at._delivered_brief(KEY)
    check("'only ADD rows' is said of THIS file by name",
          "In THIS file nothing lets this round change a delivered row" in b
          and f"in test_designs/{KEY}.csv you may only ADD rows" in b, b)
    check("…and the other cards' declared rows are named as this round's work, in their own files",
          "OTHER cards' rows" in b and "ARE this round's work" in b
          and "test_designs/ZZA-12.csv: TC-004" in b and "test_designs/ZZA-16.csv: TC-016, TC-017" in b
          and "that save is allowed" in b, b)
    at._load_contract = {KEY: {"ticket": KEY}}.get
    check("no modifies.cards: nothing is said about other cards", "OTHER cards" not in at._delivered_brief(KEY))
    at._load_contract = CONTRACTS.get
    check("a card with nothing delivered gets no paragraph", at._delivered_brief("ZZA-2") == "")
    first = at._initial_state(f"Design test cases for {KEY}.", "job-x", 5)["history"][1]["content"]
    check("it rides the first user message; the system prompt is the same as ever",
          "ALREADY DELIVERED" in first and first.startswith(f"Design test cases for {KEY}.")
          and at._initial_state("Design test cases for ZZA-2.", "j", 5)["history"][0]["content"] == at.SYSTEM_PROMPT,
          first[-400:])

    print("\n== 2. the whole file retyped, with a broken row of her own: ONE refusal ==")
    retyped = [row("TC-001", Description="Verify TC-001 (reworded)"),        # undeclared: changed
               row("TC-002", ExpectedResult="HTTP 201 Created. JSON contains {'price': 1600}"),   # declared
               # TC-003 left out of a FULL-length save = removed, undeclared
               row("TC-004"),                                                 # added
               row("TC-005", ExpectedResult="it works")]                      # added, and invalid
    res = at.save_test_design(f"{KEY}.csv", retyped)
    check("validation and scope arrive together (before: validation first, scope only once it passed)",
          res.startswith("❌ CSV Validation Failed (1 error(s) in your own rows, and this save also rewrote DELIVERED rows)")
          and "[TC-005]" in res and "TC-001 was CHANGED" in res and "TC-003 was REMOVED" in res, res)
    check("…the declared row is not a problem, and the delivered rows are not hers to fix",
          "TC-002 was" not in res and "[TC-001]" not in res, res)
    check("…and it says what to do: leave them out, one of three ways on",
          "back AS DELIVERED in your draft" in res and "do not retype them" in res
          and "NOTHING TO DELIVER: already delivered" in res and "modifies" in res, res)
    draft = at._DRAFTS[at._draft_key(f"{KEY}.csv")]
    by = {r["CaseID"]: r for r in draft}
    check("the draft has the out-of-scope rows back as delivered, in the delivered order",
          [r["CaseID"] for r in draft] == ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"]
          and by["TC-001"]["Description"] == "Verify TC-001" and by["TC-003"] == DELIVERED[2],
          [(r["CaseID"], r["Description"]) for r in draft])
    check("…and keeps what was hers: the declared change and both added rows",
          "1600" in by["TC-002"]["ExpectedResult"] and by["TC-005"]["ExpectedResult"] == "it works")

    print("\n== 3. she fixes the one row; the save goes through on the draft ==")
    calls = []
    import tools.sync_test_pipeline as stp
    _real_sync = stp.sync_test_pipeline
    stp.sync_test_pipeline = lambda issue_key, csv_file_path: calls.append(issue_key) or {"success": True}
    try:
        res2 = at.save_test_design(f"{KEY}.csv", [row("TC-005")])
    finally:
        stp.sync_test_pipeline = _real_sync
    check("one fixed row is enough — nothing retyped, nothing refused", res2.lstrip().startswith("✅"), res2[:400])
    saved = ad.read_csv_rows(os.path.join(OUT, f"{KEY}.csv"))
    sv = {r["CaseID"]: r for r in saved}
    check("the saved file: delivered rows verbatim, the declared change, the two new rows",
          [r["CaseID"] for r in saved] == ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"]
          and sv["TC-001"]["Description"] == "Verify TC-001" and "1600" in sv["TC-002"]["ExpectedResult"]
          and "1500" in sv["TC-005"]["ExpectedResult"], [(r["CaseID"], r["Description"]) for r in saved])
    check("…and the draft is gone once the save is through", at._draft_key(f"{KEY}.csv") not in at._DRAFTS)

    print("\n== 4. valid rows, out of scope: the refusal alone — and it tells the truth about the draft ==")
    res3 = at.save_test_design(f"{KEY}.csv", [row("TC-001", Description="reworded"), row("TC-002"), row("TC-003"),
                                              row("TC-006")])
    check("the scope refusal no longer says 'reproduce those rows EXACTLY'",
          res3.startswith("❌ This save rewrites test cases that were already DELIVERED")
          and "TC-001 was CHANGED" in res3 and "reproduce those rows EXACTLY" not in res3
          and "leave them out of your next save" in res3, res3)
    d3 = {r["CaseID"]: r for r in at._DRAFTS.get(at._draft_key(f"{KEY}.csv"), [])}
    check("…TC-001 is back as delivered in the draft and her added row is kept",
          d3.get("TC-001", {}).get("Description") == "Verify TC-001" and "TC-006" in d3, list(d3))
    legacy = at._check_amend_scope(f"{KEY}.csv", None, "CaseID,Description\nTC-001,changed\n")
    check("raw CSV text has no draft, so it keeps the old advice",
          "reproduce those rows EXACTLY" in legacy and "draft" not in legacy, legacy)
    at._DRAFTS.clear()

    print("\n== 5. 'nothing to deliver' ends a round on evidence, not on its word ==")
    covered = {"ticket": KEY, "business_rules": ["price is 1500 per month"], "error_contract": [], "worked_examples": []}
    at._contract_for_file = lambda filename: covered
    ad.delivered_rows = lambda ws, rel: ([dict(row("TC-001"), Covers="B1")], True)
    check("the delivered file cites every acceptance id: it stands", at._delivered_stands(KEY) == (True, ""),
          at._delivered_stands(KEY))
    two = dict(covered, business_rules=covered["business_rules"] + ["a motorcycle is 600 per month"])
    at._contract_for_file = lambda filename: two
    ok, why = at._delivered_stands(KEY)
    check("a contract with a rule no delivered row covers: it does not, and the id is named",
          ok is False and why.startswith("Acceptance ids no row covers") and "[B2]" in why, (ok, why))
    ad.delivered_rows = lambda ws, rel: ([], False)
    check("no delivered file, or a clone that cannot say: not shown, so not allowed",
          at._delivered_stands(KEY)[0] is False)
    src = open(os.path.join(ROOT, "agents", "athena", "agent.py"), encoding="utf-8").read()
    turn = src.split("def _turn(", 1)[1]
    check("the loop asks that check before it accepts the verdict without a refused save",
          "_delivered_stands(" in turn and "nothing to deliver|already stands" in turn
          and "does not cover this contract yet" in turn)

    print("\n== 6. BLOCKED on the contract is a finish, when a save was refused (ONODE-66, 16 Nov 2026) ==")
    # Her gates end their messages with "end the round with BLOCKED: contract gap — …"; the loop
    # answered "You have NOT created a Pull Request yet". She said BLOCKED nine times, correctly,
    # was refused nine times and ran out of steps — and the chain only reads BLOCKED from a round
    # that ends.
    BLOCKED = ('{"action": "task_complete", "args": {"summary": "BLOCKED — contract gap: B5, W4 cannot be shown '
               'on QA. The error_contract lists only HTTP 404 Not Found, so no row may assert the route-owned 404."}}')
    _q = at.query_qwen_with_retry
    at.query_qwen_with_retry = lambda history, **kw: BLOCKED
    try:
        st = at._initial_state(f"Design test cases for {KEY}.", "job-blocked", 6)
        out = at._turn(dict(st))
        said = str(out["history"][-1].get("content"))
        check("with NO refused save in the round, BLOCKED is not taken on her word",
              not out.get("done") and "BLOCKED rests on a refusal" in said, said[:300])
        st2 = at._initial_state(f"Design test cases for {KEY}.", "job-blocked", 6)
        st2["history"] = st2["history"] + [
            {"role": "assistant", "content": '{"action": "save_test_design", "args": {"filename": "ZZA-1.csv"}}'},
            {"role": "user", "content": "Tool Output (save_test_design): [ERROR] CSV Validation Failed (1 error(s)). "
                                        "Fix ALL issues and call save_test_design again:\n  - [TC-006] …"}]
        out = at._turn(dict(st2))
        check("after a refused save, BLOCKED ends the round — no PR demanded",
              out.get("done") and str(out.get("result")).startswith("⛔ BLOCKED — contract gap: B5, W4"), out.get("result"))
        import a2a.choreography as ch
        check("…and the chain reads that result as a contract gap for the designer",
              ch._blocked_on_contract(out.get("result")).startswith("BLOCKED — contract gap: B5, W4"))
        check("a refused save is recognised in the history; an accepted one is not",
              at._save_refused_this_round(st2["history"])
              and not at._save_refused_this_round([{"role": "user", "content": "Tool Output (save_test_design): "
                                                                               "[SUCCESS] Test Design Saved: x.csv"}]))
    finally:
        at.query_qwen_with_retry = _q
finally:
    ad.delivered_rows, at._load_contract, at._contract_for_file, at.settings = _orig[:4]
    ac._issue_key = _orig[4]
    shutil.rmtree(OUT, ignore_errors=True)
    shutil.rmtree(WORK, ignore_errors=True)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
