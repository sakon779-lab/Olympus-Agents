"""The Layout row form (DECO-86, 2 Jan 2027) — no LLM, no network.

DecoLens's first card was a layout and no row form could say "wider than 390 px at 1366x768";
the test designer read fifteen other projects' specs hunting for one and ran out of steps. Now:
core/layout_checks parses `Layout [...]`, Athena's save refuses a row outside the vocabulary,
without one viewport, or on ids the ui does not declare; Artemis's spec fidelity refuses a test
that never sets the viewport or never measures a check; and a static-web card is a UI card.

    python evals/test_layout_rows.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.config import settings  # noqa: E402,F401
from core import layout_checks as L  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    if not cond:
        FAILURES.append(name)


GOOD = ("Layout ['no horizontal scroll', \"'app-shell' width > 390\", \"'photo' beside 'list'\", "
        "\"'page' background #FFF9F2\", \"'footer' at least 16px from each side\", \"'heart' inside viewport\"]")
IDS = {"app-shell", "photo", "list", "footer", "heart"}

print("== 1. the parser ==")
kinds = [c["kind"] for c in L.parse(GOOD)]
check("every vocabulary check parses", kinds == ["no-hscroll", "width", "beside", "background", "margin", "inside"], kinds)
check("a width keeps its operator and number", L.parse(GOOD)[1]["op"] == ">" and L.parse(GOOD)[1]["n"] == 390)
check("viewport from the Steps", L.viewports("Viewport 1366x768; open /") == [(1366, 768)])
check("× is a viewport separator too", L.viewports("Viewport 320×640") == [(320, 640)])
nat = L.parse("Layout ['page' no horizontal scroll, 'app-content' width > 390, 'a' beside 'b']")
check("the ids-quoted spelling Athena wrote first (DECO-86) parses the same",
      [c["kind"] for c in nat] == ["no-hscroll", "width", "beside"] and nat[1]["ids"] == ["app-content"], nat)
check("is_layout", L.is_layout(GOOD) and not L.is_layout("HTTP 200 OK. JSON contains {'a': 1}"))

print("\n== 2. what a Layout row must carry ==")
check("a good row has no problem", L.row_problems("Viewport 1366x768; open /", GOOD, IDS) == [])
p = L.row_problems("open /", GOOD, IDS)
check("no viewport is refused, saying how", p and "Viewport <W>x<H>" in p[0], p)
p = L.row_problems("Viewport 320x640; Viewport 360x780", GOOD, IDS)
check("two viewports in one row are refused", any("one row per viewport" in x for x in p), p)
p = L.row_problems("Viewport 1366x768", "Layout ['looks right on desktop']", IDS)
check("prose is not a check — the vocabulary is named", any("vocabulary" in x and "beside" in x for x in p), p)
p = L.row_problems("Viewport 1366x768", "Layout [\"'invented-id' visible\"]", IDS)
check("an id the ui does not declare is refused", any("invented-id" in x for x in p), p)
check("no ui = ids are not judged", L.row_problems("Viewport 1366x768", "Layout [\"'x' visible\"]", None) == [])
check("'page' is always allowed", L.row_problems("Viewport 1366x768", "Layout [\"'page' background #FFFFFF\"]", IDS) == [])
check("an unclosed list is refused", any("never closed" in x for x in L.row_problems("Viewport 1x1", "Layout ['no horizontal scroll'", None)))

print("\n== 3. Athena's save ==")
settings.CURRENT_AGENT_NAME = "Athena"
from agents.athena import agent as A  # noqa: E402
row = {"CaseID": "TC-001", "TestType": "Positive", "Pre-Requisites": "None",
       "Steps": "Viewport 1366x768; open /", "ExpectedResult": GOOD,
       "Post-Assertions": "None", "Teardown": "None", "Description": "app uses the screen", "Covers": "B1"}
errs = A._validate_rows([row])
check("the form itself is accepted (no 'ExpectedResult missing')", not any("ExpectedResult missing" in e for e in errs), errs)
ui = {"screens": [{"id": "home", "elements": [{"testID": t} for t in sorted(IDS)]}]}
check("a good Layout row passes its validator", A._validate_layout_rows([row], {"ui": ui}) == [])
bad = dict(row, Steps="open /")
e = A._validate_layout_rows([bad], {"ui": ui})
check("the validator names the case and the problem", e and e[0].startswith("TC-001: Layout row"), e)
check("the validator runs in the save's one list", "_validate_layout_rows(rows, contract)" in open(
    os.path.join(os.path.dirname(A.__file__), "agent.py"), encoding="utf-8").read())
check("legacy CSV path accepts the form too", not any("ExpectedResult missing" in x for x in A._validate_csv(
    "CaseID,Description,TestType,Pre-Requisites,Steps,ExpectedResult,Post-Assertions,Teardown\n"
    "TC-001,d,Positive,None,Viewport 1366x768; open /,\"Layout ['no horizontal scroll']\",None,None\n")))

print("\n== 4. Artemis's fidelity reads the same list ==")
spec_ok = ("test.use({ viewport: { width: 1366, height: 768 } });\n"
           "const sw = await page.evaluate(() => document.documentElement.scrollWidth);\n"
           "for (const id of ['app-shell','photo','list','footer','heart']) await page.getByTestId(id).boundingBox();\n"
           "getComputedStyle(document.body).backgroundColor")
check("a test that sets the size and measures every check has no gap",
      L.spec_gaps(spec_ok, "Viewport 1366x768", GOOD) == [], L.spec_gaps(spec_ok, "Viewport 1366x768", GOOD))
g = L.spec_gaps("await page.goto('/'); await expect(page).toHaveScreenshot();", "Viewport 1366x768", GOOD)
check("a screenshot-only test is named for every unmeasured check and the viewport",
      any("1366x768" in x for x in g) and any("scrollWidth" in x for x in g) and any("boundingBox" in x for x in g), g)
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "artemis", "agent.py"),
           encoding="utf-8").read()
check("Artemis's spec fidelity calls spec_gaps", "spec_gaps(scope, *want[\"layout\"])" in src)

print("\n== 5. a static-web card is a UI card ==")
from core import ui_contract, roles  # noqa: E402
_orig = roles.stack_for
try:
    roles.stack_for = lambda agent, key=None: "static-web"
    check("static-web → UI card even when the contract summary lost its [WEB] tag",
          ui_contract.is_ui_card({"summary": "layout", "endpoints": [{"method": "GET", "path": "/"}]}, "DECO-86"))
    roles.stack_for = lambda agent, key=None: "node-ts"
    check("…a node-ts API card stays not-UI", not ui_contract.is_ui_card(
        {"summary": "quote", "endpoints": [{"method": "POST", "path": "/quote"}]}, "ONODE-1"))
finally:
    roles.stack_for = _orig

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
