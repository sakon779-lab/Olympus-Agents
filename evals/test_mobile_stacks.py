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

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
