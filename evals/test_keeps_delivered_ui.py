"""completion.keeps_delivered_ui — what a page already shows stays unless the card says otherwise.

DECO-86 (2 Jan 2027): a layout card went live without the home page's links to /brand and /guide,
a button, a line, and with a hero title the agent-drawn mockup had invented. The pages below are the
real home page's hero and links before and after, cut down (webapp/flow.html, DecoLens).

    python evals/test_keeps_delivered_ui.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("OLYMPUS_EVAL", "1")
from core import delivered_ui as d  # noqa: E402

FAILURES = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("" if ok else f"  → {detail}"))
    if not ok:
        FAILURES.append(name)


BEFORE = """<html><head><style>.hero{color:red}</style><script>var t='not text';</script></head><body>
<div class="hero"><span class="badge">🔥 ฟรี</span><h1>ชอบห้องไหน ถ่ายมาเลย<br>เดี๋ยวหาให้</h1>
<p class="muted">อัปรูปห้องที่ถูกใจ เราคัดสินค้าจากร้านในไทยที่<b>ใกล้เคียงที่สุด</b>มาให้ดู</p></div>
<button onclick="go(8)">🎯 ตอนนี้หาได้ <b>โซฟา · โต๊ะ</b> — ดูทั้งหมด ›</button>
<!-- /brand shipped with no way in -->
<a href="/brand">🏬 ยังไม่อยากอัปรูป? <b>เดินดูของทีละร้าน</b> ›</a>
<a href="/guide">📖 ไม่รู้ว่าของในรูปเรียกว่าอะไร? <b>ดูทีละแบบ</b> ›</a>
<a href="#top">↑</a><p>หรือลองจากตัวอย่าง <span id="nrooms"></span></p></body></html>"""

# PR #6 + the ui's hero: same page, links and lines gone, invented steps and title added
AFTER = """<html><body><div class="home-grid"><div class="hero">
<h1 data-testid="hero-title">ถ่ายรูปห้อง แล้วหาของแต่งบ้านที่ซื้อได้จริงในไทย</h1>
<p class="muted">อัปรูปห้องที่ถูกใจ เราคัดสินค้าจากร้านในไทยที่<b>ใกล้เคียงที่สุด</b>มาให้ดู</p></div>
<ol class="steps"><li>อัปโหลดรูปห้อง หรือเลือกห้องตัวอย่าง</li></ol></div></body></html>"""

# a layout-only change: new wrappers, classes, testids, styles — the same words and links
LAYOUT_ONLY = BEFORE.replace('<div class="hero">', '<div class="home-grid"><div class="hero" data-testid="hero">') \
                    .replace("</body>", "</div></body>").replace(".hero{color:red}", ".hero{display:grid}")

print("== what DECO-86 removed is named ==")
g = d.gaps([("webapp/flow.html", BEFORE, AFTER)], {"summary": "layout only"})
items = {i for _, _, i in g}
for want in ("/brand", "/guide", "เดินดูของทีละร้าน", "ดูทีละแบบ", "🎯 ตอนนี้หาได้", "หรือลองจากตัวอย่าง",
             "ชอบห้องไหน ถ่ายมาเลย", "เดี๋ยวหาให้", "🔥 ฟรี"):
    check(f"removed: {want}", want in items, sorted(items))
check("a script, a style and a comment are not page text", not any("not text" in i or "no way in" in i or "color" in i
                                                                   for i in items), sorted(items))
check("an in-page anchor is not a link the page loses", "#top" not in items)
check("a text still on the page is not reported", not any("ใกล้เคียงที่สุด" in i for i in items))

print("== a layout change that keeps the words passes ==")
check("new wrappers / testids / styles, same words and links → nothing", d.gaps([("p.html", BEFORE, LAYOUT_ONLY)], {}) == [],
      d.gaps([("p.html", BEFORE, LAYOUT_ONLY)], {}))

print("== the card asking is the way out ==")
contract = {"business_rules": ["Remove the 'หรือลองจากตัวอย่าง' line and the /guide link from the home page"]}
left = {i for _, _, i in d.gaps([("webapp/flow.html", BEFORE, AFTER)], contract)}
check("an item the contract names may go", "หรือลองจากตัวอย่าง" not in left and "/guide" not in left, sorted(left))
check("…the rest is still refused", "/brand" in left and "ชอบห้องไหน ถ่ายมาเลย" in left, sorted(left))

print("== source and its built copy report once; a new page removes nothing ==")
two = d.gaps([("webapp/flow.html", BEFORE, AFTER), ("web/index.html", BEFORE, AFTER)], {})
check("the same item in webapp/ and web/ is reported once", len(two) == len(g), (len(two), len(g)))
check("a page new on the branch removes nothing", d.gaps([("new.html", None, AFTER)], {}) == [])

print("== wired where the developer finishes, for the static-web stack ==")
from core.guardrails import REGISTRY  # noqa: E402
r = REGISTRY["completion.keeps_delivered_ui"]
check("registered for static-web", "static-web" in (r.stacks or ()), r.stacks)
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "hephaestus", "agent.py"),
           encoding="utf-8").read()
check("the DoD calls it", "_delivered_ui_gaps(\n" in src or "_delivered_ui_gaps(" in src.split("def _delivered_ui_gaps", 1)[1])
import tempfile  # noqa: E402
os.environ.setdefault("RECORD_HISTORY", "0")
import agents.hephaestus.agent as _hx  # noqa: E402
import core.tools.git_ops as _go  # noqa: E402
_ws = tempfile.mkdtemp()
for rel in (".olympus/contracts/DECO-86.ui.html", "webapp/flow.html"):
    os.makedirs(os.path.dirname(os.path.join(_ws, rel)), exist_ok=True)
    open(os.path.join(_ws, rel), "w", encoding="utf-8").write("<main><p>new words only</p></main>")
_rg, _cc = _go.run_git_cmd, _hx._card_contract
_go.run_git_cmd = lambda cmd, **kw: '<main><a href="/brand">แบรนด์ที่หาได้</a><p>หรือลองจากตัวอย่าง</p></main>'
_hx._card_contract = lambda ws, key: {}
try:
    check("a page of the site that lost its link is refused (the guard still works)",
          "REJECTED" in _hx._delivered_ui_gaps(_ws, "DECO-86", ["webapp/flow.html"], "static-web"))
    check("a contract's mockup is not a page of the site (DECO-86 r10: refused 3x for redrawing it)",
          _hx._delivered_ui_gaps(_ws, "DECO-86", [".olympus/contracts/DECO-86.ui.html"], "static-web") == "")
finally:
    _go.run_git_cmd, _hx._card_contract = _rg, _cc

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ all passed")
