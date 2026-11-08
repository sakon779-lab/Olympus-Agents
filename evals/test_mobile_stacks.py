# -*- coding: utf-8 -*-
"""Mobile: react-native (Hephaestus) + maestro (Artemis) stacks, and the `Screen shows` row form.

A mobile card's acceptance row asserts what the person SEES on the device — `Screen shows [...]` —
and covers an API error by showing its detail verbatim (the device never sees a status code).
Artemis turns each row into one Maestro flow <CaseID>.yaml; tool.flow_fidelity refuses a publish
while a row has no flow or a flow does not assert what its row says.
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

settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as art  # noqa: E402
import agents.athena.agent as ath  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def row(case, steps, expected, covers="B1"):
    return {"CaseID": case, "TestType": "Negative", "Description": "Verify the quote screen",
            "PreRequisites": "None", "Steps": steps, "ExpectedResult": expected,
            "Post-Assertions": "None", "Teardown": "None", "Covers": covers}


ERR = "months must be an integer from 1 to 12"
STEPS = "Tap 'vehicle-car'; enter '13' in 'months-input'; tap 'quote-button'"

print("== 1. Athena: the mobile row form ==")
check("Screen shows [...] is a valid ExpectedResult", ath._validate_rows([row("TC-001", STEPS, f"Screen shows ['{ERR}']")]) == [])
errs = ath._validate_rows([row("TC-001", STEPS, "the screen shows an error")])
check("prose is still refused, and the message names the mobile form",
      errs and any("Screen shows" in e for e in errs), errs)
EC = [{"status": 400, "body": {"detail": ERR}, "condition": "months out of range"}]
check("a Screen shows row covers the API error whose detail it shows verbatim",
      ath._validate_error_coverage([row("TC-001", STEPS, f"Screen shows ['{ERR}']")], EC) == [])
check("...and a different text does not",
      ath._validate_error_coverage([row("TC-001", STEPS, "Screen shows ['Something went wrong']")], EC) != [])

print("\n== 2. Artemis: one flow per row, asserting what the row says ==")
CSV = ("CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown,Covers\n"
       f"TC-001,Positive,Verify the quote for a car,None,\"Tap 'vehicle-car'; enter '3' in 'months-input'; tap 'quote-button'\",\"Screen shows ['4500 THB']\",None,None,W1\n"
       f"TC-002,Negative,Verify the months error,None,\"{STEPS}\",\"Screen shows ['{ERR}']\",None,None,E1\n")
FLOW1 = ('appId: com.olympus.onode\nname: X-20 TC-001 quote for a car\n---\n- launchApp:\n    clearState: true\n'
         '- tapOn:\n    id: "vehicle-car"\n- assertVisible: "4500 THB"\n')
FLOW2 = FLOW1.replace("TC-001", "TC-002").replace('"4500 THB"', f'"{ERR}"')
with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "test_designs"))
    d = os.path.join(ws, "tests", "onode_mobile", "X-20")
    os.makedirs(d)
    open(os.path.join(ws, "test_designs", "X-20.csv"), "w", encoding="utf-8").write(CSV)

    def put(name, text):
        open(os.path.join(d, name), "w", encoding="utf-8").write(text)
    put("TC-001.yaml", FLOW1)
    put("TC-002.yaml", FLOW2)
    check("faithful flows → no problems", art._check_flow_fidelity(d, ws) == [], art._check_flow_fidelity(d, ws))
    put("TC-002.yaml", FLOW1.replace("TC-001", "TC-002"))
    p = art._check_flow_fidelity(d, ws)
    check("a flow that does not assert its row's text is named", any(ERR in x for x in p), p)
    os.remove(os.path.join(d, "TC-002.yaml"))
    p = art._check_flow_fidelity(d, ws)
    check("a row with no flow is named", any("TC-002: in the CSV but no flow" in x for x in p), p)
    put("TC-002.yaml", FLOW2)
    put("TC-099.yaml", FLOW1.replace("TC-001", "TC-099"))
    p = art._check_flow_fidelity(d, ws)
    check("a flow with no CSV row is named", any(x.startswith("TC-099") for x in p), p)
    os.remove(os.path.join(d, "TC-099.yaml"))
    # 6 Nov 2026: Screen hides [...] → assertNotVisible
    open(os.path.join(ws, "test_designs", "X-20.csv"), "a", encoding="utf-8").write(
        "TC-003,Negative,no vehicle,None,\"Tap 'quote-button'\",\"Screen shows ['vehicle is required']; Screen hides ['ซื้อเลย']\",None,None,E2\n")
    put("TC-003.yaml", FLOW1.replace("TC-001", "TC-003").replace('"4500 THB"', '"vehicle is required"'))
    p = art._check_flow_fidelity(d, ws)
    check("a hidden text without assertNotVisible is named", any("TC-003" in x and "hides 'ซื้อเลย'" in x for x in p), p)
    put("TC-003.yaml", FLOW1.replace("TC-001", "TC-003").replace('"4500 THB"', '"vehicle is required"') + '- assertNotVisible: "ซื้อเลย"\n')
    check("...and passes with it", art._check_flow_fidelity(d, ws) == [], art._check_flow_fidelity(d, ws))
    os.remove(os.path.join(d, "TC-003.yaml"))
    lines = open(os.path.join(ws, "test_designs", "X-20.csv"), encoding="utf-8").read().splitlines(True)
    open(os.path.join(ws, "test_designs", "X-20.csv"), "w", encoding="utf-8").write("".join(l for l in lines if not l.startswith("TC-003")))

    print("\n== 3. the guard: warned on write, publishing refused ==")
    import core.guard_hooks as gh  # noqa: E402
    from core.guard_runtime import Block, GuardCtx, Note  # noqa: E402
    orig = gh._flow_dir_problems
    gh._flow_dir_problems = lambda rel: art._check_flow_fidelity(os.path.join(ws, rel), ws)
    try:
        put("TC-002.yaml", FLOW1.replace("TC-001", "TC-002"))
        st = {}
        n = gh.flow_fidelity_after(GuardCtx("Artemis", "write_file", {"file_path": "tests/onode_mobile/X-20/TC-002.yaml"},
                                            "maestro", st, {}, {"success": True}))
        check("writing an unfaithful flow gets a Note", isinstance(n, Note), n)
        b = gh.flow_fidelity_before(GuardCtx("Artemis", "create_pr", {"title": "x"}, "maestro", st, {}))
        check("...and create_pr is BLOCKED", isinstance(b, Block) and "Maestro flows" in b.message, b)
        put("TC-002.yaml", FLOW2)
        check("once the flows agree, publishing goes through",
              gh.flow_fidelity_before(GuardCtx("Artemis", "git_push", {}, "maestro", st, {})) is None)
    finally:
        gh._flow_dir_problems = orig

print("\n== 4. the stacks load ==")
from core import toolchain  # noqa: E402
from core.roles import list_stacks, load_stack  # noqa: E402
tc = toolchain.load("Hephaestus", "react-native")
check("react-native toolchain: jest, tsx, a .tsx screen is source and its test is a test",
      tc.runner == "jest" and tc.fence == "tsx" and tc.classify("src/screens/QuoteScreen.tsx") == "source"
      and tc.classify("src/screens/__tests__/QuoteScreen.test.tsx") == "test")
check("Metro / expo start are refused as never-returning", tc.is_blocking("npx expo start"))
check("maestro is an Artemis stack with a routing note naming one flow per CaseID",
      "maestro" in list_stacks("Artemis") and "<CaseID>.yaml" in load_stack("Artemis", "maestro").routing)

print("\n== 5. a gate scoped to a path runs only when the branch touches it (real git) ==")
import json  # noqa: E402
import subprocess  # noqa: E402
from core.tools.repo_gates import run_repo_gates  # noqa: E402


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


with tempfile.TemporaryDirectory() as tmp:
    bare, ws = os.path.join(tmp, "qa.git"), os.path.join(tmp, "qa")
    git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
    git(tmp, "clone", "-q", bare, ws)
    os.makedirs(os.path.join(ws, ".olympus"))
    gates = {"gates": [{"name": "api-e2e", "run": "exit 0"},
                       {"name": "mobile-e2e", "run": "exit 7", "when_changed": "tests/x_mobile/"}]}
    open(os.path.join(ws, ".olympus", "gates.json"), "w").write(json.dumps(gates))
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "init")
    git(ws, "push", "-q", "origin", "main")
    git(ws, "checkout", "-q", "-b", "feature/X-1")
    os.makedirs(os.path.join(ws, "tests", "x"))
    open(os.path.join(ws, "tests", "x", "X-1.spec.ts"), "w").write("// api card")
    r = run_repo_gates(ws)
    st = {x["name"]: x["status"] for x in r["results"] if x["name"] in ("api-e2e", "mobile-e2e")}
    check("an API card's branch → the Maestro gate is skipped", st == {"api-e2e": "passed", "mobile-e2e": "skipped"}, st)
    # the card's OWN suite folder is never a bystander: Artemis's round forces it (ONODE-14 revision,
    # 5 Nov 2026 — the flows were already on the branch, the gate skipped, and he edited a flow to wake it)
    r = run_repo_gates(ws, always_under=["tests/x_mobile/X-2/"])
    st = {x["name"]: x["status"] for x in r["results"] if x["name"] == "mobile-e2e"}
    check("always_under (the round's own suite) runs a when_changed gate with no diff under it", st == {"mobile-e2e": "failed"}, st)
    r = run_repo_gates(ws, always_under=["tests/x/"])
    st = {x["name"]: x["status"] for x in r["results"] if x["name"] == "mobile-e2e"}
    check("...but another suite's folder does not wake it", st == {"mobile-e2e": "skipped"}, st)
    os.makedirs(os.path.join(ws, "tests", "x_mobile", "X-2"))
    open(os.path.join(ws, "tests", "x_mobile", "X-2", "TC-001.yaml"), "w").write("appId: x")
    r = run_repo_gates(ws)
    st = {x["name"]: x["status"] for x in r["results"] if x["name"] == "mobile-e2e"}
    check("a branch with a mobile flow → the Maestro gate runs (and its red counts)", st == {"mobile-e2e": "failed"}, st)
    git(ws, "checkout", "-q", "-f", "main")
    git(ws, "clean", "-fdq")
    r = run_repo_gates(ws, all_gates=True)
    st = {x["name"]: x["status"] for x in r["results"] if x["name"] == "mobile-e2e"}
    check("the regression of record (all_gates) runs it on main", st == {"mobile-e2e": "failed"}, st)

print("\n== 6. ONODE-14: an Artemis round is a pass only on evidence ==")
import a2a.choreography as ch  # noqa: E402
v = art._round_verdict("11 of 12 flows red; not committed", "blocked", ran_green=False)
check("status blocked + red latest run → ⛔, and the chain reads it as a failure",
      v.startswith("⛔") and not ch._ok(v), v)
v = art._round_verdict("all flows green, PR opened", None, ran_green=False)
check("no word of failure, but the latest run did not pass → still ⛔", v.startswith("⛔"), v)
v = art._round_verdict("all green", "blocked", ran_green=True)
check("green run but the agent says blocked → ⛔", v.startswith("⛔"), v)
check("green run, nothing said against it → a pass", ch._ok(art._round_verdict("all green, PR #5", "done", True)))
# ONODE-15: Artemis HALTED on the run's token cap (every gate red) and returned None
check("a halted round (None) is not a success", not ch._ok(None) and not ch._ok(""))
check("a '⏸️ HALTED' result is not a success", not ch._ok("⏸️ HALTED at step 20: token cap"))
# ...and a red QA after merge is no longer a dead end (nobody listened to tests.failed)
import core.tools.jira_ops as jo  # noqa: E402
posted = []
orig_comment = jo.add_issue_comment
jo.add_issue_comment = lambda key, text: posted.append((key, text)) or True
try:
    out = ch.on_tests_failed({"payload": {"issue_key": "ONODE-15", "summary": "ONODE-8 suite: 503 x8"}})
    check("tests.failed → the card gets a comment with Artemis's words, nothing reverted",
          out == [] and posted and posted[0][0] == "ONODE-15" and "503 x8" in posted[0][1], posted)
    check("tests.failed is wired in CHOREOGRAPHY", ch.on_tests_failed in ch.CHOREOGRAPHY["tests.failed"])
finally:
    jo.add_issue_comment = orig_comment

print("\n== 6b. ONODE-17: a card with no acceptance obligations skips QA design, still runs the regression ==")
import core.tools.apollo_client as ac  # noqa: E402
import core.ci as ci  # noqa: E402
orig_gdc, orig_reg = ac.get_design_contract, ci.regression_now
ac.get_design_contract = lambda key: {"business_rules": ["the script moves blank rows"],
                                      "test_layers": {"B1": "unit"}}
ci.regression_now = lambda key: "Repo gates: PASSED\n- node_demo-e2e: passed"
try:
    check("every obligation in the unit layer → no acceptance ids", ch._acceptance_ids("ONODE-17") == [])
    out = ch.on_design_approved_athena({"payload": {"issue_key": "ONODE-17"}})
    check("...Athena is not asked: testcsv.approved, marked no_acceptance",
          [(e["type"], e["payload"].get("no_acceptance")) for e in out] == [("testcsv.approved", True)], out)
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-17"}})
    check("...after deploy the API regression runs with no LLM → tests.passed",
          [e["type"] for e in out] == ["tests.passed"] and "no acceptance" in out[0]["payload"]["summary"], out)
    ci.regression_now = lambda key: "Repo gates: FAILED\n- node_demo-e2e: failed"
    check("...a red regression → tests.failed",
          [e["type"] for e in ch.on_deploy_done({"payload": {"issue_key": "ONODE-17"}})] == ["tests.failed"])
    ac.get_design_contract = lambda key: None
    check("an unreadable contract → None (the normal path runs, QA is never skipped on a guess)",
          ch._acceptance_ids("ONODE-17") is None)
    # a test-maintenance card (8 Nov 2026): no acceptance id of its own, its deliverable IS other
    # cards' rows — Athena and Artemis must still run
    ac.get_design_contract = lambda key: {"business_rules": ["mocked ids are each test's own"],
                                          "test_layers": {"B1": "unit"},
                                          "modifies": {"cards": {"ONODE-8": ["TC-001"]}}}
    check("no own acceptance ids but modifies.cards → QA work remains", ch._no_qa_work("ONODE-39") is False)
finally:
    ac.get_design_contract, ci.regression_now = orig_gdc, orig_reg

print("\n== 6c. ONODE-17: a SCRIPT endpoint is not smoked as a URL ==")
settings.CURRENT_AGENT_NAME = "Hermes"
import agents.hermes.agent as hermes  # noqa: E402
SCRIPT_C = {"endpoints": [{"method": "SCRIPT", "path": "api/scripts/quarantine_blank_txn_id.ts"}],
            "worked_examples": [{"input": {}, "expected": {}}]}
check("only HTTP endpoints are smoke/surface targets", hermes._http_endpoints(SCRIPT_C) == [])
orig_gdc2 = ac.get_design_contract
ac.get_design_contract = lambda key: SCRIPT_C
try:
    ok, rep = hermes._smoke_test("ONODE-17", {"url": "http://localhost:8006"}, ".")
    check("...the smoke is skipped, saying why (no 'http://localhost:8006api/…')",
          ok and "not HTTP" in rep, rep)
finally:
    ac.get_design_contract = orig_gdc2
settings.CURRENT_AGENT_NAME = "Artemis"

print("\n== 7. the QA build may call an http:// QA API (release builds refuse cleartext) ==")
import core.mobile_deploy as md  # noqa: E402
with tempfile.TemporaryDirectory() as app:
    mdir = os.path.join(app, "android", "app", "src", "main")
    os.makedirs(mdir)
    mf = os.path.join(mdir, "AndroidManifest.xml")
    open(mf, "w").write('<manifest><application android:name=".MainApplication"></application></manifest>')
    check("http API → usesCleartextTraffic added to the generated manifest",
          md._allow_cleartext_for_qa(app, "http://10.0.2.2:8006") and
          'android:usesCleartextTraffic="true"' in open(mf).read())
    check("...once", md._allow_cleartext_for_qa(app, "http://10.0.2.2:8006") == "")
    open(mf, "w").write('<manifest><application android:name=".MainApplication"></application></manifest>')
    check("https API → the manifest is left alone",
          md._allow_cleartext_for_qa(app, "https://qa.example.test") == "" and "Cleartext" not in open(mf).read())

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
