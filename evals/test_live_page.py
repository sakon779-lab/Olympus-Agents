# -*- coding: utf-8 -*-
"""A page that already ships is drawn from what it shows (core/live_page, DECO-86, 2 Jan 2027).

  1. which pages and widths a card works on
  2. placeholders: `เจอ {n} ชิ้น` matches a number, never words; whitespace never matters
  3. the save check: invented / dropped / named by the card / dynamic left out
  4. the brief Iris starts from
  5. only for a stack the guardrail covers, with a QA address
  6. Iris: the check runs at save under the project's policy; the brief rides the first message
  7. the ui: dynamic is a bool; a placeholder text is found in the mockup as a pattern
  8. Athena: a row copies a dynamic text WITH its placeholder
  9. Artemis: dynamic elements are masked in screenshots; a placeholder is asserted as a pattern
 10. the visual review knows masked blocks and placeholders
 11. real data (when a renderer and DecoLens's QA stack answer): DECO-86's r10 mockup is refused,
     the running page as its own mockup passes

No network (section 11 reads localhost only, skipped when it cannot).
"""
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"

from core import live_page as lp  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


CONTRACT = {"summary": "Home page responsive at 390px, 768px and 1366px",
            "endpoints": [{"method": "GET", "path": "/"}, "GET /guide", "POST /api/search"],
            "business_rules": ["the page keeps its content"], "out_of_scope": ["no new copy"]}

SNAP = {1366: {"testids": {
    "home-app-content": {"visible": True, "box": [93, 0, 1180, 768],
                         "text": "decolens!\n🔥 ฟรี\nชอบห้องไหน ถ่ายมาเลย\nเดี๋ยวหาให้\n📷 อัปโหลดรูปห้อง\n"
                                 "หรือลองจากตัวอย่าง (5 ห้อง)\nห้องโทนครีมมินิมอล\nเจอ 3 ชิ้น"},
    "samples-grid": {"visible": True, "box": [109, 392, 589, 418], "text": "ห้องโทนครีมมินิมอล\nเจอ 3 ชิ้น"},
    "result-count-text": {"visible": False, "box": [0, 0, 0, 0], "text": ""}},
    "links": [["/brand", "🏬 เดินดูของทีละร้าน"], ["/guide", "📖 ดูทีละแบบ"]],
    "text": "decolens!\n🔥 ฟรี\nชอบห้องไหน ถ่ายมาเลย\nเดี๋ยวหาให้\n📷 อัปโหลดรูปห้อง\nหรือลองจากตัวอย่าง (5 ห้อง)",
    "all": "decolens! 🔥 ฟรี ชอบห้องไหน ถ่ายมาเลย เดี๋ยวหาให้ 📷 อัปโหลดรูปห้อง หรือลองจากตัวอย่าง (5 ห้อง) "
           "เจอ\n3\nชิ้นที่หาให้ได้ 1\nเตรียมการค้นหา"}}
UI = {"screens": [{"id": "home", "elements": [
    {"testID": "home-app-content", "role": "text", "label": "x"},
    {"testID": "samples-grid", "role": "list", "label": "rooms", "dynamic": True},
    {"testID": "result-count-text", "role": "text", "label": "count", "dynamic": True}],
    "states": [{"name": "desktop-1366", "shows": ["เจอ {n} ชิ้นที่หาให้ได้", "ชอบห้องไหน ถ่ายมาเลย"]}]}]}


def mock(body: str) -> str:
    return f'<html><body><section data-state="desktop-1366"><div data-testid="home-app-content">{body}</div></section></body></html>'


GOOD = mock("<p>decolens!</p><span>🔥 ฟรี</span><h1>ชอบห้องไหน ถ่ายมาเลย<br>เดี๋ยวหาให้</h1>"
            "<button>📷 อัปโหลดรูปห้อง</button><p>หรือลองจากตัวอย่าง (5 ห้อง)</p>"
            "<div data-testid='samples-grid'><div>ห้องตัวอย่าง A</div><div>เจอ 9 ชิ้น</div></div>"
            "<b data-testid='result-count-text'>เจอ 4 ชิ้นที่หาให้ได้</b><div><span>1</span><span>เตรียมการค้นหา</span></div>")

print("== 1. pages and widths ==")
check("GET pages only, never an API", lp.page_paths(CONTRACT) == ["/", "/guide"], lp.page_paths(CONTRACT))
check("the widths the card names", lp.widths_for(CONTRACT) == (390, 768, 1366), lp.widths_for(CONTRACT))
check("none named = the default three", lp.widths_for({"summary": "make it nice"}) == lp.DEFAULT_WIDTHS)

print("\n== 2. placeholders ==")
check("{n} matches a number", lp._matches("เจอ {n} ชิ้นที่หาให้ได้", "… เจอ 12 ชิ้นที่หาให้ได้ …"))
check("{n} does not match words", not lp._matches("เจอ {n} ชิ้นที่หาให้ได้", "เจอ หลาย ชิ้นที่หาให้ได้"))
check("{…} matches any words", lp._matches("ห้อง {…} พร้อมแล้ว", "ห้อง โทนครีม พร้อมแล้ว"))
check("whitespace never matters (spans on one line vs split)", lp._matches("1เตรียมการค้นหา", "1\nเตรียมการค้นหา"))
check("a literal text still has to be there", not lp._matches("ฟรีตลอดชีพ", "🔥 ฟรี"))

print("\n== 3. the save check ==")
snaps = {"/": SNAP}
check("the page's own content, dynamic lists marked → no gap", lp.mockup_gaps(GOOD, UI, snaps, CONTRACT) == [],
      lp.mockup_gaps(GOOD, UI, snaps, CONTRACT))
bad = GOOD.replace("<p>decolens!</p>", "<p>เกี่ยวกับ DecoLens</p>").replace("<button>📷 อัปโหลดรูปห้อง</button>",
                                                                          "<div>1. ถ่ายรูป 2. ค้นหา 3. ซื้อ</div>")
g = lp.mockup_gaps(bad, UI, snaps, CONTRACT)
check("an invented link word and made-up steps are INVENTED", any("INVENTED" in x and "เกี่ยวกับ DecoLens" in x
                                                                  and "ถ่ายรูป" in x for x in g), g)
check("the page's name and upload button left out are DROPPED", any("DROPPED" in x and "decolens!" in x
                                                                    and "อัปโหลดรูปห้อง" in x for x in g), g)
named = dict(CONTRACT, business_rules=["the header link reads 'เกี่ยวกับ DecoLens'"])
check("a text the card names is not invented", not any("เกี่ยวกับ DecoLens" in x for x in lp.mockup_gaps(bad, UI, snaps, named)))
undyn = {"screens": [{"id": "home", "elements": [{"testID": "home-app-content"}]}]}
g2 = lp.mockup_gaps(GOOD, undyn, snaps, CONTRACT)
check("a sample room drawn with other data, not marked dynamic → refused", any("ห้องตัวอย่าง A" in x for x in g2), g2)
check("a container the mockup does not draw is not judged for DROPPED",
      lp.mockup_gaps(mock("<p>ชอบห้องไหน ถ่ายมาเลย</p>").replace("home-app-content", "other-box"), UI, snaps, CONTRACT) == [])
check("a screen hidden at load still counts as the page's (the result count)",
      lp.mockup_gaps(mock("<p>ชอบห้องไหน ถ่ายมาเลย</p><b>เจอ 3 ชิ้นที่หาให้ได้</b>").replace("home-app-content", "result-box"),
                     undyn, snaps, CONTRACT) == [])
check("no snapshot = no verdict", lp.mockup_gaps(bad, UI, {}, CONTRACT) == [])
check("the same id drawn in several states reads as separate runs",
      lp._mockup_blocks('<i data-testid="b">🔥 ฟรี</i><i data-testid="b">🔥 ฟรี</i>')["b"].split() == ["🔥", "ฟรี", "🔥", "ฟรี"])

print("\n== 4. the brief ==")
b = lp.brief(snaps, UI)
check("it says the page ships and what the save refuses", "ALREADY SHIPS" in b and "INVENTED" in b and "DROPPED" in b)
check("…gives each element's box and text, and the links", "samples-grid [109, 392, 589, 418]" in b and "/brand" in b, b[:600])
check("…and what a person reads, top to bottom", "อัปโหลดรูปห้อง" in b and "top to bottom" in b)
check("…and how to write a value that changes", "{n}" in b and '"dynamic": true' in b)
check("no page, no brief", lp.brief({}) == "")

print("\n== 5. when it applies ==")
import core.roles as roles  # noqa: E402
_sf, _dp = roles.stack_for, roles.declared_project
roles.declared_project = lambda key: {"deploy": {"url": "http://localhost:8096/"}}
roles.stack_for = lambda agent, key: "static-web"
check("static-web with a QA address → the base URL", lp.applies("DECO-86", CONTRACT) == "http://localhost:8096")
roles.stack_for = lambda agent, key: "node-ts"
check("a stack the guardrail does not cover → not applied", lp.applies("ONODE-9", CONTRACT) is None)
roles.stack_for = lambda agent, key: "static-web"
check("a card with no page → not applied", lp.applies("DECO-86", {"endpoints": ["POST /api/x"]}) is None)
roles.declared_project = lambda key: {}
check("no QA address → not applied", lp.applies("DECO-86", CONTRACT) is None)
roles.declared_project = lambda key: {"deploy": {"url": "http://localhost:8096"}}
seen = []
got = lp.page_snapshots("DECO-86", CONTRACT, runner=lambda url, widths: seen.append((url, widths)) or SNAP)
check("a snapshot per page, at the card's widths", set(got) == {"/", "/guide"} and
      ("http://localhost:8096/guide", (390, 768, 1366)) in seen, seen)

print("\n== 6. Iris ==")
import agents.iris.agent as iris  # noqa: E402
_ps = lp.page_snapshots
lp.page_snapshots = lambda key, contract, runner=None: snaps
os.environ.pop("OLYMPUS_POLICY_ARTIFACT_UI_KEEPS_PAGE", None)
import core.guard_fires as gf  # noqa: E402
_fired = gf.fired
gf.fired = lambda *a, **k: None
g = iris._keeps_page_gaps("DECO-86", CONTRACT, UI, bad)
check("enforce: the save is refused with both gaps, named by the guardrail",
      len(g) == 2 and all(x.startswith("artifact.ui_keeps_page:") for x in g), g)
check("…and a good mockup saves", iris._keeps_page_gaps("DECO-86", CONTRACT, UI, GOOD) == [])
os.environ["OLYMPUS_POLICY_ARTIFACT_UI_KEEPS_PAGE"] = "advisory"
check("advisory: printed, not refused", iris._keeps_page_gaps("DECO-86", CONTRACT, UI, bad) == [])
os.environ["OLYMPUS_POLICY_ARTIFACT_UI_KEEPS_PAGE"] = "off"
check("off: not run", iris._keeps_page_gaps("DECO-86", CONTRACT, UI, bad) == [])
os.environ.pop("OLYMPUS_POLICY_ARTIFACT_UI_KEEPS_PAGE", None)
lp.page_snapshots = lambda key, contract, runner=None: (_ for _ in ()).throw(RuntimeError("no node"))
check("a renderer that fails gives no verdict", iris._keeps_page_gaps("DECO-86", CONTRACT, UI, bad) == [])
lp.page_snapshots = lambda key, contract, runner=None: snaps
_gc = iris._get_contract
iris._get_contract = lambda key: CONTRACT
iris._stack_for_task = lambda agent, task: "static-web"
st = iris._initial_state("Design the ui for DECO-86", "job-1", 5)
check("the first message carries the running page", "ALREADY SHIPS" in st["history"][-1]["content"]
      and st["history"][-1]["content"].startswith("Design the ui for DECO-86"))
lp.page_snapshots = lambda key, contract, runner=None: {}
st = iris._initial_state("Design the ui for DECO-86", "job-2", 5)
check("a new page (nothing running) → the task alone", st["history"][-1]["content"] == "Design the ui for DECO-86")
lp.page_snapshots, iris._get_contract, gf.fired = _ps, _gc, _fired
import core.loop_graph as _lg  # noqa: E402
_rl = iris._run_loop
iris._run_loop = lambda **kw: {"saved": True, "done": False, "halted": None}
check("a ui saved on the round's last step is delivered (DECO-86 r12 paused a published ui)",
      str(iris.run_iris_task("DECO-86", max_steps=1, job_id="t")).startswith("✅"))
iris._run_loop = lambda **kw: {"saved": False, "done": False, "halted": None}
check("…and none saved is still the failure", str(iris.run_iris_task("DECO-86", max_steps=1, job_id="t2")).startswith("❌"))
iris._run_loop = _rl
check("the save calls the check", "_keeps_page_gaps(key, contract, ui, mockup_html)" in
      open(iris.__file__, encoding="utf-8").read())

print("\n== 7. the ui ==")
from core import ui_contract as uc  # noqa: E402
c = {"ui": {"source": "iris", "mockup": ".olympus/contracts/DECO-86.ui.html", "screens": [
    {"id": "home", "title": "Home", "elements": [{"testID": "result-count-text", "role": "text", "label": "n",
                                                   "dynamic": "yes"}],
     "states": [{"name": "initial", "shows": ["x"]}]}]}}
check("dynamic must be true or false", any("`dynamic` is true or false" in g for g in uc.validate_ui(c)))
ui_p = {"screens": [{"id": "home", "states": [{"name": "s", "shows": ["เจอ {n} ชิ้นที่หาให้ได้"]}]}]}
check("a placeholder text is found in the mockup as its pattern",
      not any("does not show" in g for g in uc.validate_mockup('<section data-state="s">เจอ 3 ชิ้นที่หาให้ได้</section>', ui_p)))
check("…and missing when the words differ",
      any("does not show" in g for g in uc.validate_mockup('<section data-state="s">พบ 3 รายการ</section>', ui_p)))

print("\n== 8. Athena ==")
from agents.athena.agent import _validate_screen_values  # noqa: E402
rows = [{"CaseID": "TC-008", "ExpectedResult": "Screen shows ['เจอ 3 ชิ้นที่หาให้ได้']"},
        {"CaseID": "TC-009", "ExpectedResult": "Screen shows ['เจอ {n} ชิ้นที่หาให้ได้']"},
        {"CaseID": "TC-010", "ExpectedResult": "Screen shows ['ชอบห้องไหน ถ่ายมาเลย']"}]
errs = _validate_screen_values(rows, {"ui": UI})
check("one example value of a dynamic text is refused (DECO-86 TC-008)", len(errs) == 1 and errs[0].startswith("TC-008")
      and "เจอ {n} ชิ้นที่หาให้ได้" in errs[0], errs)
check("no ui = nothing to judge", _validate_screen_values(rows, {}) == [])

print("\n== 9. Artemis ==")
spec_bad = "await page.screenshot({ path: 'results/playwright/shots/DECO-86-TC-008.png' });"
g = lp.spec_mask_gaps(spec_bad, UI)
check("a screenshot without the dynamic masks is named", g and "samples-grid" in g[0] and "result-count-text" in g[0], g)
spec_ok = ("await page.screenshot({ path: 'x.png', mask: [page.getByTestId('samples-grid'), "
           "page.getByTestId('result-count-text')] });")
check("…masked, it passes", lp.spec_mask_gaps(spec_ok, UI) == [])
check("a placeholder asserted literally is named", any("RegExp" in x for x in lp.spec_mask_gaps(
    spec_ok + "\nawait expect(page.getByText('เจอ {n} ชิ้นที่หาให้ได้')).toBeVisible();", UI)))
art = open(os.path.join(os.path.dirname(iris.__file__), "..", "artemis", "agent.py"), encoding="utf-8").read()
check("spec fidelity reads both (masks and patterns)", "spec_mask_gaps(spec_text, _ui)" in art and "has_placeholder(text)" in art)
check("the pattern Artemis is told to write matches the screen",
      re.search(lp.placeholder_regex("เจอ {n} ชิ้นที่หาให้ได้"), "เจอ 7 ชิ้นที่หาให้ได้") is not None)

print("\n== 10. the visual review ==")
from core import visual_review as vr  # noqa: E402
check("the design comparison ignores masked blocks and item counts", "masked on purpose" in vr.FIDELITY_PROMPT
      and "how many items" in vr.FIDELITY_PROMPT)
check("the text review reads a placeholder as any value", "{n} = any number" in vr.PROMPT)

print("\n== 11. real data (DecoLens QA, when it answers) ==")
roles.stack_for, roles.declared_project = _sf, _dp
real = None
try:
    os.environ.setdefault("DESIGN_RENDER_DIR", r"D:\Project\qa-automation-repo")
    real = lp.snapshot("http://localhost:8096/", (390, 1366))
except Exception as e:  # noqa: BLE001
    print(f"  (skipped: {e})")
fx = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "deco86")
if real and os.path.isdir(fx):
    c10 = json.load(open(os.path.join(fx, "contract_r10.json"), encoding="utf-8"))
    g = lp.mockup_gaps(open(os.path.join(fx, "mockup_r10.html"), encoding="utf-8").read(), c10["ui"], {"/": real}, c10)
    check("DECO-86's r10 mockup is refused: invented words and dropped content",
          any("INVENTED" in x for x in g) and any("DROPPED" in x and "อัปโหลดรูปห้อง" in x for x in g), g)
    page = re.sub(r"<script.*?</script>", "", open(os.path.join(fx, "page_rendered.html"), encoding="utf-8").read(), flags=re.S)
    dyn = {"screens": [{"id": "home", "elements": [{"testID": "samples-grid", "dynamic": True}]}]}
    check("a closed overlay (slid out of a clipping parent) is not the page's visible text",
          not any(x in real[1366]["testids"]["home-app-content"]["text"] for x in ("ซ่อนหมุดนี้", "ไปที่ร้าน")))
    check("the running page as its own mockup passes", lp.mockup_gaps(page, dyn, {"/": real}, c10) == [],
          lp.mockup_gaps(page, dyn, {"/": real}, c10))
else:
    print("  (skipped: no renderer, DecoLens QA not answering, or no fixtures)")

print("\n== 12. round 13: a dynamic value in a state, the look of a page that ships ==")
from core import ui_contract as _uc  # noqa: E402
from core import visual_review as _vr  # noqa: E402
_ui13 = {"source": "iris", "mockup": "x.ui.html", "screens": [{"id": "search-result", "title": "ผลลัพธ์",
         "elements": [{"testID": "result-count-text", "role": "text", "label": "เจอ {n} ชิ้นที่หาให้ได้", "dynamic": True}],
         "states": [{"name": "phone-390", "when": "X3", "via": "action", "shows": ["เจอ 3 ชิ้นที่หาให้ได้"]}]}]}
_g = _uc._dynamic_literals(_ui13)
check("a state showing one VALUE of a dynamic element's placeholder label is refused (r13's 'เจอ 3 ชิ้น')",
      len(_g) == 1 and "เจอ {n} ชิ้นที่หาให้ได้" in _g[0], _g)
_ui13b = json.loads(json.dumps(_ui13))
_ui13b["screens"][0]["states"][0]["shows"] = ["เจอ {n} ชิ้นที่หาให้ได้"]
check("…the same state written with the placeholder passes", _uc._dynamic_literals(_ui13b) == [])
check("Athena's check knows the element's placeholder even when no state carries it",
      "เจอ {n} ชิ้นที่หาให้ได้" in lp.shown_placeholders(_ui13))
check("the picture review does not ask the VLM for a value that changes (the test asserts its pattern)",
      _vr.review_shot("nope.png", ["เจอ {n} ชิ้นที่หาให้ได้"], [])["error"] == "no screen expectations")
_ui13b["existing_page"] = True
check("the developer is told the look of a page that ships stays", "ALREADY SHIPS" in _uc.brief(_ui13b)
      and "ALREADY SHIPS" not in _uc.brief(dict(_ui13b, restyle=True)))
_seen = []
import core.vlm_client as _vc  # noqa: E402
_orig = _vc.describe_image
_vc.describe_image = lambda data, prompt: (_seen.append(prompt), '{"matches": true, "differences": []}')[1]
_rs, _sbs = _vr.render_state, _vr.side_by_side
_vr.render_state = lambda html, state, png, **k: True
_vr.side_by_side = lambda a, b: b"png"
try:
    _vr.design_fidelity("shot.png", "<html></html>", "phone-390", arrangement=True)
    _vr.design_fidelity("shot.png", "<html></html>", "phone-390")
finally:
    _vc.describe_image, _vr.render_state, _vr.side_by_side = _orig, _rs, _sbs
check("a page that ships is compared on ARRANGEMENT (borders, boxes, icons ignored); a new page on its full design",
      _seen and "ARRANGEMENT only" in _seen[0] and "card boxes vs plain rows" in _seen[0]
      and "ARRANGEMENT only" not in _seen[-1])
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "artemis", "agent.py"), encoding="utf-8").read()
check("Artemis asks for the arrangement review when the ui marks an existing page",
      'arrangement = bool(ui.get("existing_page")) and not ui.get("restyle")' in _src)
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "iris", "agent.py"), encoding="utf-8").read()
check("Iris's save marks the ui an existing page when its pages answer on QA", 'ui["existing_page"] = True' in _src)

print("\n== 13. round 14: one state, at its own width ==")
_ui14 = {"screens": [
    {"id": "home", "states": [{"name": "desktop-1366", "when": "W1", "shows": ["a"]}, {"name": "phone-320", "when": "W3", "shows": ["a"]}]},
    {"id": "result", "states": [{"name": "desktop-1366", "when": "W4", "shows": ["b"]}]}]}
check("the result screen's 'desktop-1366' is the SECOND section of that name; home's the first",
      _vr.state_ref_for_case(_ui14, ["W4"]) == ("desktop-1366", 1) and _vr.state_ref_for_case(_ui14, ["W1"]) == ("desktop-1366", 0))
check("a state is drawn at the row's viewport, else the width in its name (r14 drew phone-320 at 1280)",
      _vr.width_for("phone-320")[0] == 320 and _vr.width_for("x", (768, 1024)) == (768, 1024) and _vr.width_for("error")[0] == 1280)
_seen_html = []
import core.design_system as _ds  # noqa: E402
_r = _ds.render
_ds.render = lambda path, png, width=0, height=0: (_seen_html.append((open(path, encoding="utf-8").read(), width)), True)[1]
try:
    _vr.render_state('<html><head></head><body><section data-state="desktop-1366">HOME</section>'
                     '<section data-state="desktop-1366">RESULT</section></body></html>', "desktop-1366", "x.png",
                     width=1366, nth=1)
finally:
    _ds.render = _r
_h, _w = _seen_html[0]
check("only the nth section keeps the state's name; the other screen's is hidden",
      'data-state="desktop-1366">RESULT' in _h and 'data-state="desktop-1366--other-screen">HOME' in _h and _w == 1366)
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "athena", "agent.py"), encoding="utf-8").read()
check("Athena judges the dynamic values on every row of the card's own file, delivered ones too",
      "_validate_screen_values(rows, contract)" in _src and "delivered\n                # ones too" in _src.replace("delivered ones too", "delivered\n                # ones too") or "delivered ones too" in _src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all live-page checks passed")
