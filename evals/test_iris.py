# -*- coding: utf-8 -*-
"""Iris — the UI contract: one section, one mockup, three gates that read it (5 Nov 2026).

  1. validate_ui: testIDs kebab-case + unique, roles, labels, states, `when` ids, every declared
     error shown by a state or declared hidden with a reason
  2. validate_mockup: data-testid per element, data-state per state, every shown text, no script
  3. is_ui_card: [WEB]/[MOBILE] tags, /web endpoints, a react-native stack, or a ui already there
  4. the chain: a UI card without ui → ui.requested (Themis defers); Iris's publish → design.ready
     with ui_done → Themis reviews; a non-UI card goes straight to review
  5. Athena: a Screen row driving an undeclared testID is refused; declared ids pass; no ui = silent
  6. Hephaestus react-native DoD: a ui testID in no source file is named
  7. Iris's save: gaps refuse (nothing written); a sound ui+mockup is placed, committed, published
  8. the role: tools == TOOLS, guardrails resolve, listens/emits wired

No LLM, no network, no git. Run: python evals/test_iris.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Iris"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:600])


from core import ui_contract as uc  # noqa: E402

CONTRACT = {
    "ticket": "ONODE-14", "app": "mobile", "summary": "[MOBILE] quote screen",
    "endpoints": [{"method": "POST", "path": "/passes/quote"}],
    "error_contract": [{"condition": "months bad", "status": 400, "body": {"detail": "months must be an integer from 1 to 12"}},
                       {"condition": "vehicle bad", "status": 400, "body": {"detail": "vehicle must be car or motorcycle"}}],
    "worked_examples": [{"input": {"vehicle": "car", "months": 3}, "expected": {"price": 4500}}],
    "business_rules": ["price = rate * months"], "edge_cases": [],
}
UI = {"source": "iris", "mockup": ".olympus/contracts/ONODE-14.ui.html",
      "screens": [{"id": "quote", "title": "คำนวณราคาบัตรรายเดือน",
                   "elements": [{"testID": "vehicle-car", "role": "button", "label": "รถยนต์"},
                                {"testID": "months-input", "role": "input", "label": "จำนวนเดือน"},
                                {"testID": "quote-button", "role": "button", "label": "คำนวณราคา"},
                                {"testID": "price-text", "role": "text"},
                                {"testID": "error-text", "role": "text"}],
                   "states": [{"name": "initial", "shows": ["ONODE Parking"]},
                              {"name": "result", "when": "W1", "via": "action", "shows": ["4500", "THB"]},
                              {"name": "error:months", "when": "E1", "via": "action", "shows": ["months must be an integer from 1 to 12"]}]}],
      "hidden_errors": [{"detail": "vehicle must be car or motorcycle", "why": "the vehicle is a two-button choice; the error cannot occur on the device"}]}
HTML = """<!doctype html><html><body>
<article data-screen="quote">
 <section data-state="initial"><h1>ONODE Parking</h1><button data-testid="vehicle-car">รถยนต์</button>
  <input data-testid="months-input"><button data-testid="quote-button">คำนวณราคา</button></section>
 <section data-state="result"><p data-testid="price-text">4500 THB</p></section>
 <section data-state="error:months"><p data-testid="error-text">months must be an integer from 1 to 12</p></section>
</article></body></html>"""
# the design checks (7 Nov 2026) want tokens on :root and no colour literal elsewhere; the project's
# system is stubbed in section 7, and this mockup embeds it with system faces (nothing to load)
TOKENS = """:root { --color-bg: #f6f3ee; --color-surface: #ffffff; --color-ink: #1f1b16; --color-muted: #6b6259;
  --color-line: #e2dbd1; --color-accent: #0b6e4f; --color-on-accent: #ffffff; --color-danger: #a23b2a;
  --font-display: "Segoe UI", sans-serif; --font-body: system-ui, sans-serif; --text-base: 16px;
  --space-1: 6px; --space-2: 12px; --space-3: 20px; --space-4: 32px; --radius: 10px; }"""
STYLED = HTML.replace("<html><body>", "<html><head><style>" + TOKENS + """
body { background: var(--color-bg); color: var(--color-ink); font-family: var(--font-body); }
h1 { font-family: var(--font-display); } button { background: var(--color-accent); color: var(--color-on-accent); }
</style></head><body>""")

print("== 0. Themis: publish-time review (pre_ui) vs gate 1 ==")
# ONODE-24 (6 Nov 2026): the review Prometheus runs at publish said "UI card without a `ui`
# section", so he fabricated one and looped; Iris never ran. pre_ui tolerates the missing
# section and refuses a fabricated one; gate 1 (after Iris) still demands it.
import agents.themis.agent as th0  # noqa: E402
import core.contract_store as cs0  # noqa: E402
_orig0 = (th0.get_design_contract, cs0.ui_mockup_from_git)
WEB = dict(CONTRACT, summary="[WEB] quote page", endpoints=[{"method": "GET", "path": "/web/quote"}])
try:
    th0.get_design_contract = lambda key: WEB
    cs0.ui_mockup_from_git = lambda key, base_branch="main": None
    g = th0.review_design("ONODE-24", pre_ui=True).get("gaps") or []
    check("pre_ui: a UI card without ui is NOT faulted for it", not any("UI card without" in x for x in g), g)
    g = th0.review_design("ONODE-24").get("gaps") or []
    check("gate 1: the same contract IS faulted (Iris must have run)", any("UI card without" in x for x in g), g)
    th0.get_design_contract = lambda key: dict(WEB, ui=dict(UI, source="iris", mockup=".olympus/contracts/ONODE-24.ui.html"))
    g = th0.review_design("ONODE-24", pre_ui=True).get("gaps") or []
    check("pre_ui: a ui section with no mockup on the branch = written before Iris → drop it",
          any("written before Iris" in x and "Drop the `ui` key" in x for x in g), g)
    cs0.ui_mockup_from_git = lambda key, base_branch="main": HTML
    g = th0.review_design("ONODE-24", pre_ui=True).get("gaps") or []
    check("pre_ui: ui + mockup on the branch (a revision after Iris) is reviewed normally, not dropped",
          not any("written before Iris" in x or "UI card without" in x for x in g), g)
finally:
    th0.get_design_contract, cs0.ui_mockup_from_git = _orig0

print("== 1. validate_ui ==")
check("a sound ui has no gaps", uc.validate_ui(dict(CONTRACT, ui=UI)) == [], uc.validate_ui(dict(CONTRACT, ui=UI)))
check("no ui section", uc.validate_ui(CONTRACT) == ["no `ui` section"])
bad = json.loads(json.dumps(UI))
bad["screens"][0]["elements"][0]["testID"] = "Vehicle_Car"
bad["screens"][0]["elements"].append({"testID": "months-input", "role": "button", "label": "x"})
bad["screens"][0]["elements"].append({"testID": "go", "role": "button"})
bad["screens"][0]["states"][1]["when"] = "W9"
bad["screens"][0]["states"][2]["shows"] = []
del bad["hidden_errors"]
gaps = uc.validate_ui(dict(CONTRACT, ui=bad))
check("kebab-case, duplicate id, missing label, unknown obligation, empty shows, unshown error — each named",
      any("not kebab-case" in g for g in gaps) and any("declared twice" in g for g in gaps)
      and any("'go' (button) has no label" in g for g in gaps) and any("'W9' is not an obligation" in g for g in gaps)
      and any("`shows` must be a non-empty" in g for g in gaps)
      and any("'vehicle must be car or motorcycle' is shown by no state" in g for g in gaps)
      and any("'months must be an integer from 1 to 12' is shown by no state" in g for g in gaps), gaps)
h = json.loads(json.dumps(UI))
h["hidden_errors"][0]["why"] = ""
check("a hidden error needs its why", any("say why" in g for g in uc.validate_ui(dict(CONTRACT, ui=h))))
# 6 Nov 2026: a state is also what it HIDES
import copy as _copy  # noqa: E402
UIH = _copy.deepcopy(UI)
UIH["screens"][0]["states"][1]["hides"] = ["ซื้อเลย"]
check("`hides` on a state is sound", uc.validate_ui(dict(CONTRACT, ui=UIH)) == [], uc.validate_ui(dict(CONTRACT, ui=UIH)))
bad = _copy.deepcopy(UIH); bad["screens"][0]["states"][1]["hides"] = ["", 3]
check("hides must be non-empty texts", any("`hides` must be" in g for g in uc.validate_ui(dict(CONTRACT, ui=bad))))
bad = _copy.deepcopy(UIH); bad["screens"][0]["states"][1]["hides"] = list(bad["screens"][0]["states"][1]["shows"][:1])
check("a text in both shows and hides is named", any("both `shows` and `hides`" in g for g in uc.validate_ui(dict(CONTRACT, ui=bad))))
check("hidden_texts / hides_for read them", uc.hidden_texts(UIH) == {"ซื้อเลย"}
      and uc.hides_for(UIH, [UIH["screens"][0]["states"][1].get("when")]) == {"ซื้อเลย"} and uc.hides_for(UIH, ["ZZ9"]) == set())
check("screen_expectations parses shows and hides",
      uc.screen_expectations("Screen shows ['a', 'b']; Screen hides ['c']") == (["a", "b"], ["c"])
      and uc.screen_expectations("HTTP 200 OK") == ([], []))
hm = dict(UI, source="human", reference_images=["https://jira/att/1"])
check("a human mockup needs ui.notes (what it left unshown / what Iris added)",
      any("ui.notes is empty" in g for g in uc.validate_ui(dict(CONTRACT, ui=hm))))
check("...and notes must be real lines", any("ui.notes must be" in g for g in uc.validate_ui(dict(CONTRACT, ui=dict(hm, notes=[""])))))
check("notes present → no notes gap", not any("ui.notes" in g for g in uc.validate_ui(dict(CONTRACT, ui=dict(hm, notes=["mockup covers every state; added error:months"])))))

print("\n== 2. validate_mockup ==")
check("the mockup agrees", uc.validate_mockup(HTML, UI) == [], uc.validate_mockup(HTML, UI))
_st = UIH["screens"][0]["states"][1]["name"]
_leak = HTML.replace(f'data-state="{_st}"', f'data-state="{_st}"', 1)
import re as _re  # noqa: E402
_leak = _re.sub(r'(<section[^>]*data-state="' + _re.escape(_st) + r'"[^>]*>)', r'\1<a>ซื้อเลย</a>', HTML, count=1)
check("a hidden text rendered inside its state's block is named",
      any("hides it" in g for g in uc.validate_mockup(_leak, UIH)), uc.validate_mockup(_leak, UIH))
check("...and the clean mockup passes the hides check", not any("hides it" in g for g in uc.validate_mockup(HTML, UIH)))
gaps = uc.validate_mockup(HTML.replace('data-testid="quote-button"', "").replace("4500 THB", "4500 บาท")
                          .replace('data-state="error:months"', "") + "<script>x()</script>", UI)
check("missing testid, changed text, missing state block and a script are each named",
      any('data-testid="quote-button"' in g for g in gaps) and any("'THB'" in g for g in gaps)
      and any('data-state="error:months"' in g for g in gaps) and any("no <script>" in g for g in gaps), gaps)

print("\n== 3. is_ui_card ==")
check("tags / web endpoints / existing ui / plain API",
      uc.is_ui_card({"summary": "[WEB] page"}) and uc.is_ui_card({"endpoints": [{"path": "/web/login"}]})
      and uc.is_ui_card({"ui": UI}) and not uc.is_ui_card({"summary": "[API] quote", "endpoints": [{"path": "/passes"}]}))
import core.roles as roles  # noqa: E402
orig_sf = roles.stack_for
roles.stack_for = lambda agent, key=None: "react-native"
check("a react-native card is a UI card by its stack", uc.is_ui_card({"summary": "quote", "endpoints": []}, "ONODE-14"))
roles.stack_for = orig_sf
check("testids_in_steps reads the quoted kebab ids",
      uc.testids_in_steps("Tap 'vehicle-car'; enter '3' in 'months-input'; tap 'quote-button'") == {"vehicle-car", "months-input", "quote-button"})

print("\n== 4. the chain: Iris before gate 1 for a UI card ==")
import a2a.choreography as ch  # noqa: E402
import agents.themis.agent as th  # noqa: E402
import agents.iris.agent as ia  # noqa: E402
calls = []
orig = (th.review_design, th.advance_card, th.get_design_contract, ia.run_iris_task)
th.review_design = lambda key: calls.append(("review", key)) or {"approved": True}
th.advance_card = lambda key, stage: {"success": True}
CONTRACTS = {"ONODE-14": dict(CONTRACT)}
th.get_design_contract = lambda key: CONTRACTS.get(key, {})
ia.run_iris_task = lambda task, **kw: calls.append(("iris", task)) or "✅ published"
try:
    ev = {"payload": {"issue_key": "ONODE-14", "revision": 1}}
    out = ch.on_design_ready_review(ev)
    check("UI card without ui → ui.requested, no review yet",
          out and out[0]["type"] == "ui.requested" and out[0]["payload"]["revision"] == 1 and calls == [], (out, calls))
    out = ch.on_ui_requested(out[0])
    check("Iris runs and re-emits design.ready with ui_done",
          calls and calls[0][0] == "iris" and "ONODE-14" in calls[0][1] and out[0]["type"] == "design.ready"
          and out[0]["payload"]["ui_done"] is True and out[0]["payload"]["revision"] == 1, (calls, out))
    out = ch.on_design_ready_review(out[0])
    check("...then Themis reviews (ui_done) → design.approved", ("review", "ONODE-14") in calls and out[0]["type"] == "design.approved", (calls, out))
    calls.clear()
    CONTRACTS["ONODE-14"] = dict(CONTRACT, ui=UI)
    out = ch.on_design_ready_review(ev)
    check("a UI card whose contract already has ui goes straight to review", calls == [("review", "ONODE-14")] and out[0]["type"] == "design.approved")
    calls.clear()
    CONTRACTS["ONODE-9"] = {"summary": "[API] fee quote", "endpoints": [{"path": "/fees/quote"}]}
    out = ch.on_design_ready_review({"payload": {"issue_key": "ONODE-9"}})
    check("a plain API card never goes to Iris", calls == [("review", "ONODE-9")] and out[0]["type"] == "design.approved")
    ia.run_iris_task = lambda task, **kw: None
    out = ch.on_ui_requested({"payload": {"issue_key": "ONODE-14"}})
    check("Iris halting (None) pauses the chain — no design.ready", out == [])
    check("the wiring", ch.CHOREOGRAPHY["ui.requested"] == [ch.on_ui_requested])
finally:
    th.review_design, th.advance_card, th.get_design_contract, ia.run_iris_task = orig

print("\n== 5. Athena: Screen rows drive declared testIDs only ==")
import agents.athena.agent as at  # noqa: E402
rows = [{"CaseID": "TC-001", "Steps": "Tap 'vehicle-car'; enter '3' in 'months-input'; tap 'quote-button'",
         "ExpectedResult": "Screen shows ['4500', 'THB']"},
        {"CaseID": "TC-002", "Steps": "Tap 'vehicle-truck'; tap 'submit-btn'", "ExpectedResult": "Screen shows ['x']"},
        {"CaseID": "TC-003", "Steps": "POST /passes/quote with 'made-up-id'", "ExpectedResult": "HTTP 200 JSON contains {}"}]
errs = at._validate_screen_testids(rows, dict(CONTRACT, ui=UI))
check("TC-002's invented ids are refused by name; TC-001 passes; the API row is not judged",
      len(errs) == 1 and "TC-002" in errs[0] and "'submit-btn'" in errs[0] and "'vehicle-truck'" in errs[0], errs)
check("no ui on the contract = nothing to judge", at._validate_screen_testids(rows, CONTRACT) == [])
# artifact.screen_hides (6 Nov 2026)
_when = UIH["screens"][0]["states"][1].get("when")
_rowh = {"CaseID": "TC-003", "Steps": "Tap 'quote-button'", "ExpectedResult": "Screen shows ['4500 THB']", "Covers": _when}
check("a row covering a state that hides a text must say Screen hides",
      any("Screen hides ['ซื้อเลย']" in e for e in at._validate_screen_hides([_rowh], dict(CONTRACT, ui=UIH))),
      at._validate_screen_hides([_rowh], dict(CONTRACT, ui=UIH)))
_rowh2 = dict(_rowh, ExpectedResult="Screen shows ['4500 THB']; Screen hides ['ซื้อเลย']")
check("...and passes once it does", at._validate_screen_hides([_rowh2], dict(CONTRACT, ui=UIH)) == [],
      at._validate_screen_hides([_rowh2], dict(CONTRACT, ui=UIH)))
_rowh3 = dict(_rowh, ExpectedResult="Screen shows ['4500 THB']; Screen hides ['ghost text']", Covers="")
check("a hidden text no ui state declares is refused", any("no ui state declares hidden" in e for e in at._validate_screen_hides([_rowh3], dict(CONTRACT, ui=UIH))))
check("no ui = nothing to judge (hides)", at._validate_screen_hides([_rowh], CONTRACT) == [])

print("\n== 6. Hephaestus DoD on react-native: every ui testID is in the source ==")
ws = tempfile.mkdtemp(prefix="iris_ws_")
os.makedirs(os.path.join(ws, "src", "screens"))
open(os.path.join(ws, "src", "screens", "Quote.tsx"), "w", encoding="utf-8").write(
    'export const Q = () => <View><Button testID="vehicle-car"/><TextInput testID="months-input"/>'
    '<Button testID="quote-button"/><Text testID="price-text"/></View>')
os.makedirs(os.path.join(ws, "node_modules", "x"))
open(os.path.join(ws, "node_modules", "x", "i.js"), "w").write('testID="error-text"')
check("the missing id is named; node_modules does not count",
      uc.missing_testids_in_source(UI, ws) == ["error-text"], uc.missing_testids_in_source(UI, ws))
import agents.hephaestus.agent as ha  # noqa: E402
check("Hephaestus's helper reads the contract on the branch and judges only react-native",
      ha._ui_missing_testids(ws, "python-fastapi") == [] and callable(ha._ui_missing_testids))

print("\n== 7. Iris's save tool ==")
placed, published = [], []
import agents.prometheus.agent as pa  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
import core.tools.git_ops as go  # noqa: E402
orig2 = (ia._get_contract, pa._ensure_design_workspace, pa._persist_contract, ac.publish_design_contract, go.commit_and_push_paths,
         ia.ds.design_system_from_git)
ia.ds.design_system_from_git = lambda key, base_branch="main": {"tokens_css": TOKENS, "guide": "# g", "ref": "origin/main"}
ia._get_contract = lambda key: dict(CONTRACT)
pa._ensure_design_workspace = lambda key: ws
pa._persist_contract = lambda c, fn: placed.append((fn, c)) or (os.path.join(ws, fn), os.path.join(ws, fn[:-5] + ".md"))
ac.publish_design_contract = lambda key: published.append(key) or "✅ published"
go.commit_and_push_paths = lambda w, rels, msg: placed.append(("commit", rels, msg)) or "✅ pushed"
try:
    out = ia.save_ui_contract("ONODE-14", dict(UI, screens=[]), STYLED)
    check("gaps refuse the save and nothing is written", out.startswith("[ERROR]") and "ui.screens is empty" in out and placed == [], (out, placed))
    out = ia.save_ui_contract("onode-14", json.dumps(UI), STYLED)
    check("a sound ui + mockup: contract merged with ui, mockup committed, contract published",
          out.startswith("[SUCCESS]") and placed[0][0] == "ONODE-14.json" and placed[0][1]["ui"]["screens"] == UI["screens"]
          and placed[1][0] == "commit" and placed[1][1] == [".olympus/contracts/ONODE-14.ui.html"]
          and published == ["ONODE-14"] and os.path.exists(os.path.join(ws, ".olympus", "contracts", "ONODE-14.ui.html")), (out, placed, published))
    check("the identity went back to Iris after the placement", settings.CURRENT_AGENT_NAME == "Iris")
    check("LAST_CODE_BLOCK is substituted from the last ```html block",
          ia._substitute_html("x\n```html\n<a>\n```\ny\n```html\n<b>\n```\n{}", {"mockup_html": "LAST_CODE_BLOCK", "k": 1}) == {"mockup_html": "<b>\n", "k": 1})
finally:
    (ia._get_contract, pa._ensure_design_workspace, pa._persist_contract, ac.publish_design_contract, go.commit_and_push_paths,
     ia.ds.design_system_from_git) = orig2

print("\n== 8. the role ==")
from core.roles import load_role  # noqa: E402
role = load_role("Iris")
check("tools == TOOLS", sorted(role.tools) == sorted(ia.TOOLS), (role.tools, list(ia.TOOLS)))
check("the prompt opens with the identity", ia.SYSTEM_PROMPT.startswith('You are "Iris"'))
check("listens ui.requested, emits design.ready", role.listens == {"ui.requested": "on_ui_requested"} and role.emits == ["design.ready"])
from core.guardrails import REGISTRY  # noqa: E402
ids = {g.id for g in REGISTRY} if not isinstance(REGISTRY, dict) else set(REGISTRY)
check("the five new guardrails are registered", {"artifact.ui_contract", "artifact.ui_mockup", "review.ui", "tool.testids_from_ui", "completion.ui_testids"} <= ids, ids)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("\n== 11. how a state is reached decides how it is tested (ONODE-50, 9 Nov 2026) ==")
from core import ui_contract as _uc  # noqa: E402
import agents.athena.agent as _ath  # noqa: E402
UIV = {"screens": [{"id": "buy", "states": [
    {"name": "initial", "shows": ["ยืนยันซื้อ"]},
    {"name": "error:plate", "when": "B12", "via": "action", "shows": ["plate is required"]},
    {"name": "error:link", "when": "E1", "via": "load", "shows": ["ลิงก์ไม่ถูกต้อง"]}]}]}
check("a state with no `via` is a gap at Iris's save; a declared one is not",
      _uc.missing_via({"screens": [{"id": "s", "states": [{"name": "initial"}, {"name": "x"}]}]})
      and _uc.missing_via(UIV) == [])
rows = [{"CaseID": "TC-013", "Steps": "Call GET /web/buy?vehicle=car&months=1",
         "ExpectedResult": "HTTP 200 OK. HTML contains ['plate is required']", "Covers": "B12"},
        {"CaseID": "TC-001", "Steps": "Call GET /web/buy?vehicle=truck&months=1",
         "ExpectedResult": "HTTP 200 OK. HTML contains ['ลิงก์ไม่ถูกต้อง']", "Covers": "E1"},
        {"CaseID": "TC-020", "Steps": "Open GET /web/buy?vehicle=car&months=1; tap 'confirm-button'",
         "ExpectedResult": "Screen shows ['plate is required']", "Covers": "B12"}]
errs = _ath._validate_state_rows(rows, {"ui": UIV})
check("an action state asserted on the first HTML is refused, naming the browser form; a load state and a "
      "browser row are not", len(errs) == 1 and errs[0].startswith("TC-013") and "browser form" in errs[0], errs)
rows53 = [{"CaseID": "TC-009", "Steps": "Call GET /web/buy?vehicle=car&months=1", "Covers": "B7, X1",
           "ExpectedResult": "HTTP 200 OK. HTML contains ['class=\"alert-danger\"', 'plate is required']"},
          {"CaseID": "TC-002", "Steps": "Call GET /web/buy?vehicle=car&months=1", "Covers": "W1",
           "ExpectedResult": "HTTP 200 OK. HTML contains ['ยืนยันซื้อ']"}]
UI53 = {"screens": [{"id": "buy", "states": [dict(UIV["screens"][0]["states"][0], shows=["ยืนยันซื้อ", "ราคารวม"]),
                                            UIV["screens"][0]["states"][1],
                                            {"name": "success", "when": "W2", "via": "action", "shows": ["ราคา", "active"]}]}]}
errs = _ath._validate_state_rows(rows53 + [{"CaseID": "TC-003", "Steps": "Call GET /web/buy", "Covers": "W1",
                                            "ExpectedResult": "HTTP 200 OK. HTML contains ['ราคารวม']"}], {"ui": UI53})
check("ONODE-53: a row covering a style rule (B7) that asserts a text ONLY an acted state shows is refused too; "
      "a text inside the first page's own text ('ราคา' in 'ราคารวม') is not",
      len(errs) == 1 and errs[0].startswith("TC-009") and "plate is required" in errs[0], errs)
check("a ui that never says `via` (before 9 Nov 2026) is not judged",
      _ath._validate_state_rows(rows, {"ui": {"screens": [{"id": "b", "states": [
          {"name": "initial"}, {"name": "error:plate", "when": "B12"}]}]}}) == [])

print("all passed")
