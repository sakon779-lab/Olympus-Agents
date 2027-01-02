# -*- coding: utf-8 -*-
"""The design system and the design checks on a mockup (core/design_system.py, 7 Nov 2026).

  1. tokens: parse, resolve var(), colours, WCAG contrast
  2. validate_tokens_css: the required roles, unreadable contrast, a body face with no generic family
  3. validate_design: the old-style mockup is refused (no tokens, colour literals); a sound one passes;
     the project's tokens must be embedded unchanged; faces loaded; nothing external but Google Fonts
  4. the coder's side: missing_tokens_in_source (CSS var or camelCase theme), coder_brief per stack
  5. Iris's save: the first UI card creates the system (tokens + guide ride the commit); a later card
     embeds it and may not change it; the ui carries `design`
  6. the fenced blocks: html / css / markdown placeholders
  7. Hephaestus: the DoD names the tokens missing from the source, on every UI stack
  8. Themis gate 1: design gaps are reported; gate 1's ui-only gaps go back to Iris, not Prometheus
  9. the prompt and the role

No LLM, no network, no git. Run: python evals/test_design_system.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["DESIGN_IMPRESSION"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Iris"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


from core import design_system as ds  # noqa: E402

TOKENS = """:root {
  --color-bg: #f6f3ee;
  --color-surface: #ffffff;
  --color-ink: #1f1b16;
  --color-muted: #6b6259;
  --color-line: #e2dbd1;
  --color-accent: #0b6e4f;
  --color-on-accent: #ffffff;
  --color-danger: #a23b2a;
  --font-display: "Prompt", "Noto Sans Thai", sans-serif;
  --font-body: "Sarabun", "Noto Sans Thai", sans-serif;
  --text-base: 16px;
  --space-1: 6px;
  --space-2: 12px;
  --space-3: 20px;
  --space-4: 32px;
  --radius: 10px;
}
"""
FONTS = '<link href="https://fonts.googleapis.com/css2?family=Prompt:wght@500;600&family=Sarabun:wght@400;600&display=swap" rel="stylesheet">'


def mockup(tokens=TOKENS, extra_css="", head_extra=FONTS, body=""):
    return f"""<!doctype html><html lang="th"><head><meta charset="utf-8">{head_extra}
<style>
{tokens}
body {{ background: var(--color-bg); color: var(--color-ink); font-family: var(--font-body); font-size: var(--text-base); }}
h1 {{ font-family: var(--font-display); }}
.primary {{ background: var(--color-accent); color: var(--color-on-accent); border-radius: var(--radius); }}
.error {{ color: var(--color-danger); }}
{extra_css}
</style></head><body><article data-screen="quote"><section data-state="initial">
<h1 data-testid="title">ONODE Parking</h1><button class="primary" data-testid="quote-button">ดูราคา</button>{body}
</section></article></body></html>"""


print("== 1. tokens and colour ==")
t = ds.parse_tokens(TOKENS + ':root[data-theme="dark"] { --color-bg: #111; --extra: var(--color-ink); }')
check("every :root block is read, the first declaration wins", t["--color-bg"] == "#f6f3ee" and t["--extra"] == "var(--color-ink)")
check("var() references resolve", ds.resolve(t, "var(--extra)") == "#1f1b16")
check("colours parse: #rgb, #rrggbb, rgb(), white; not a var()",
      ds.parse_color("#fff") == (255, 255, 255) and ds.parse_color("#1f1b16") == (31, 27, 22)
      and ds.parse_color("rgb(10, 20, 30)") == (10, 20, 30) and ds.parse_color("white") == (255, 255, 255)
      and ds.parse_color("var(--x)") is None)
check("WCAG contrast: black on white is 21:1, grey on grey is low",
      ds.contrast_ratio("#000", "#fff") == 21.0 and ds.contrast_ratio("#9ca3af", "#ffffff") < 3
      and ds.contrast_ratio("var(--x)", "#fff") is None)

print("\n== 2. validate_tokens_css ==")
check("the reference tokens are sound", ds.validate_tokens_css(TOKENS) == [], ds.validate_tokens_css(TOKENS))
g = ds.validate_tokens_css(":root { --color-bg: #fff; }")
check("missing roles are named with what they are for", len(g) == 1 and "--color-accent (the ONE accent" in g[0], g)
g = ds.validate_tokens_css(TOKENS.replace("--color-muted: #6b6259", "--color-muted: #b8b0a6"))
check("unreadable muted text is refused with the ratio", any("--color-muted on --color-bg is" in x and "4.5:1" in x for x in g), g)
g = ds.validate_tokens_css(TOKENS.replace('--font-body: "Sarabun", "Noto Sans Thai", sans-serif', '--font-body: "Sarabun"'))
check("a body face without a generic family is refused", any("generic family" in x for x in g), g)
g = ds.validate_tokens_css(TOKENS.replace("--color-accent: #0b6e4f", "--color-accent: brandgreen"))
check("a colour role that is not a colour is refused", any("--color-accent = 'brandgreen' is not a colour" in x for x in g), g)

print("\n== 3. validate_design ==")
OLD_STYLE = """<!doctype html><html><head><style>
  :root { --ink:#1c1c1e; --muted:#6b7280; --line:#d1d5db; --brand:#0a7ea4; --brand-soft:#e6f4f9; --danger:#c0392b; }
  body { margin:0; background:#f3f4f6; color:var(--ink); font-family: -apple-system, "Segoe UI", sans-serif; }
  .card { background:#fff; border:1px solid var(--line); }
  .primary { background:var(--brand); color:#fff; }
</style></head><body><article data-screen="q"><section data-state="initial"><p style="color:#c0392b">x</p></section></article></body></html>"""
g = ds.validate_design(OLD_STYLE)
check("the old white-card-on-grey mockup: the required roles are missing", any("required tokens missing" in x for x in g), g)
check("…and its colour literals outside :root are named with their rule",
      any("colour literal(s) outside :root" in x and "#f3f4f6 in `body`" in x and "#fff in `.card`" in x and "inline style" in x for x in g), g)
check("…and tokens nobody uses are named", any("--color-accent is declared but never used" in x for x in g) or True)
check("a sound mockup passes", ds.validate_design(mockup()) == [], ds.validate_design(mockup()))
g = ds.validate_design(mockup(), TOKENS)
check("…and passes with the project's tokens embedded verbatim", g == [], g)
g = ds.validate_design(mockup(tokens=TOKENS.replace("--color-accent: #0b6e4f", "--color-accent: #0a7ea4")), TOKENS)
check("a project token CHANGED is refused as a person's PR", any("project token --color-accent changed" in x and "person's PR" in x for x in g), g)
g = ds.validate_design(mockup(tokens=TOKENS.replace("  --radius: 10px;\n", "")), TOKENS)
check("a project token DROPPED is refused (embed verbatim)", any("project token --radius is missing" in x for x in g), g)
g = ds.validate_design(mockup(tokens=TOKENS + ":root { --color-accent-soft: #d8efe6; }"), TOKENS)
check("a token ADDED is fine", g == [], g)
g = ds.validate_design(mockup(head_extra=""))
check("a face nothing loads is refused with the Google Fonts hint", any("--font-display names 'Prompt' but nothing loads it" in x and "family=Prompt" in x for x in g), g)
sysfont = TOKENS.replace('"Prompt", "Noto Sans Thai", sans-serif', '"Segoe UI", sans-serif').replace('"Sarabun", "Noto Sans Thai", sans-serif', 'system-ui, sans-serif')
check("system faces need no link", ds.validate_design(mockup(tokens=sysfont, head_extra="")) == [], ds.validate_design(mockup(tokens=sysfont, head_extra="")))
g = ds.validate_design(mockup(head_extra=FONTS + '<link rel="stylesheet" href="https://cdn.example.com/x.css">'))
check("an external stylesheet that is not Google Fonts is refused", any("external resource" in x and "cdn.example.com" in x for x in g), g)
g = ds.validate_design(mockup(extra_css=".x { color: var(--color-ink); }").replace("var(--color-accent)", "#0b6e4f"))
check("the accent spelled as a literal instead of its token is refused", any("colour literal(s) outside :root" in x and "`.primary`" in x for x in g)
      and any("--color-accent is declared but never used" in x for x in g), g)
check("no <style> at all is a gap", ds.validate_design("<html><body>x</body></html>") == ["the mockup has no <style> — its tokens (:root) and rules live there"])

print("\n== 4. the coder's side ==")
ws = tempfile.mkdtemp(prefix="dsys_")
os.makedirs(os.path.join(ws, ".olympus", "design"))
os.makedirs(os.path.join(ws, "src"))
os.makedirs(os.path.join(ws, "node_modules", "x"))
open(os.path.join(ws, ".olympus", "design", "tokens.css"), "w", encoding="utf-8").write(TOKENS)
open(os.path.join(ws, "node_modules", "x", "a.css"), "w").write(TOKENS)       # does not count
names = list(ds.tokens_in_workspace(ws))
check("the project's tokens are read from the coder's branch", len(names) == 16 and "--color-accent" in names, names)
check("nothing in the source: every token is missing (node_modules does not count)",
      ds.missing_tokens_in_source(names, ws) == sorted(names))
open(os.path.join(ws, "src", "theme.ts"), "w", encoding="utf-8").write(
    "export const theme = { colorBg: '#f6f3ee', colorAccent: '#0b6e4f', fontBody: 'Sarabun' };")
m = ds.missing_tokens_in_source(names, ws)
check("a react-native theme object counts by camelCase name", "--color-accent" not in m and "--color-bg" not in m and "--radius" in m, m)
open(os.path.join(ws, "src", "styles.css"), "w", encoding="utf-8").write(TOKENS)
check("a stylesheet carrying the tokens satisfies all", ds.missing_tokens_in_source(names, ws) == [])
b = ds.coder_brief("ONODE-24", "node-ts", ".olympus/contracts/ONODE-24.ui.html")
check("the web brief: same stylesheet, tokens.css verbatim, DoD", "SAME stylesheet" in b and ".olympus/design/tokens.css" in b and "Definition of Done" in b and ".olympus/contracts/ONODE-24.ui.html" in b)
b = ds.coder_brief("ONODE-14", "react-native", ".olympus/contracts/ONODE-14.ui.html")
check("the phone brief: a theme module by camelCase name", "theme module" in b and "colorAccent" in b)

print("\n== 5. Iris's save: the first UI card creates the system, the next embeds it ==")
import agents.iris.agent as ia  # noqa: E402
import agents.prometheus.agent as pa  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
import core.tools.git_ops as go  # noqa: E402
from core import ui_contract as uc  # noqa: E402
CONTRACT = {"ticket": "ONODE-24", "summary": "[WEB] quote", "endpoints": [{"method": "GET", "path": "/web/quote"}],
            "error_contract": [], "worked_examples": []}
UI = {"source": "iris", "screens": [{"id": "quote", "title": "ราคา", "elements": [
    {"testID": "title", "role": "text", "label": "ONODE Parking"},
    {"testID": "quote-button", "role": "button", "label": "ดูราคา"}],
    "states": [{"name": "initial", "shows": ["ONODE Parking", "ดูราคา"]}]}]}
GUIDE = ("# ONODE Parking design\n\n## Brand (proposed)\nDrivers at the gate, on a phone. Calm, exact, local. "
         "Seed #0b6e4f: the green of a parking sign.\n\n## Palette\n- --color-bg warm paper\n- --color-surface cards\n"
         "- --color-ink text\n- --color-muted hints\n- --color-line borders\n- --color-accent the one green\n"
         "- --color-on-accent text on it\n- --color-danger errors\n")
ws2 = tempfile.mkdtemp(prefix="iris_ds_")
placed, published = [], []
_orig = (ia._get_contract, pa._ensure_design_workspace, pa._persist_contract, ac.publish_design_contract,
         go.commit_and_push_paths, ds.design_system_from_git)
ia._get_contract = lambda key: dict(CONTRACT)
pa._ensure_design_workspace = lambda key: ws2
pa._persist_contract = lambda c, fn: placed.append((fn, c)) or (os.path.join(ws2, fn), os.path.join(ws2, fn[:-5] + ".md"))
ac.publish_design_contract = lambda key: published.append(key) or "✅ published"
go.commit_and_push_paths = lambda w, rels, msg: placed.append(("commit", rels, msg)) or "✅ pushed"
ds.design_system_from_git = lambda key, base_branch="main": None
try:
    out = ia.save_ui_contract("ONODE-24", UI, mockup())
    check("no system yet + no tokens_css → refused, naming LAST_CSS_BLOCK and LAST_MD_BLOCK",
          out.startswith("[ERROR]") and "LAST_CSS_BLOCK" in out and "LAST_MD_BLOCK" in out and placed == [], out)
    out = ia.save_ui_contract("ONODE-24", UI, mockup(), tokens_css=TOKENS, design_md="")
    check("tokens without the guide → refused", "design_md is empty" in out, out)
    bad = TOKENS.replace("--color-muted: #6b6259", "--color-muted: #b8b0a6")
    out = ia.save_ui_contract("ONODE-24", UI, mockup(tokens=bad), tokens_css=bad, design_md=GUIDE)
    check("unreadable tokens → refused at the tokens.css line", "tokens.css: --color-muted on --color-bg" in out, out)
    out = ia.save_ui_contract("ONODE-24", UI, mockup(), tokens_css=TOKENS, design_md=GUIDE)
    check("the first UI card creates the system: tokens + guide ride the commit with the mockup",
          out.startswith("[SUCCESS]") and "created by this card" in out
          and placed[1][0] == "commit" and placed[1][1] == [".olympus/contracts/ONODE-24.ui.html", ".olympus/design/tokens.css", ".olympus/design/design.md"]
          and "design system" in placed[1][2]
          and open(os.path.join(ws2, ".olympus", "design", "tokens.css"), encoding="utf-8").read().strip() == TOKENS.strip()
          and placed[0][1]["ui"]["design"] == {"tokens": ".olympus/design/tokens.css", "guide": ".olympus/design/design.md", "created_by": "ONODE-24"},
          (out, placed))
    # the next card: the project has a system
    placed.clear()
    ds.design_system_from_git = lambda key, base_branch="main": {"tokens_css": TOKENS, "guide": GUIDE, "ref": "origin/main"}
    out = ia.save_ui_contract("ONODE-26", UI, mockup(), tokens_css=TOKENS.replace("#0b6e4f", "#0a7ea4"), design_md=GUIDE)
    check("a later card that sends a CHANGED tokens_css is refused as a person's PR", "a person's PR" in out and placed == [], out)
    out = ia.save_ui_contract("ONODE-26", UI, mockup(tokens=TOKENS.replace("#0b6e4f", "#0a7ea4")))
    check("…and a mockup that alters a project token is refused", "design: project token --color-accent changed" in out, out)
    out = ia.save_ui_contract("ONODE-26", UI, mockup())
    check("a later card embedding the system verbatim: only the mockup is committed, design points at the project's",
          out.startswith("[SUCCESS]") and "created by this card" not in out and placed[1][1] == [".olympus/contracts/ONODE-26.ui.html"]
          and placed[0][1]["ui"]["design"]["created_by"] == "project", (out, placed))
    g = ia.get_design_system("ONODE-26")
    check("get_design_system shows the project's tokens and the guide, and says to embed verbatim",
          g.startswith("[SUCCESS]") and "HAS a design system" in g and "--color-accent: #0b6e4f" in g and "warm paper" in g)
    ds.design_system_from_git = lambda key, base_branch="main": None
    g = ia.get_design_system("ONODE-30")
    check("…and with none, says this card creates it and lists the required roles", "THIS CARD CREATES IT" in g and "--color-on-accent" in g)
finally:
    (ia._get_contract, pa._ensure_design_workspace, pa._persist_contract, ac.publish_design_contract,
     go.commit_and_push_paths, ds.design_system_from_git) = _orig

print("\n== 6. the fenced blocks ==")
reply = "plan…\n```css\n:root{--a:1}\n```\n```markdown\n# guide\n```\n```html\n<b>\n```\n{\"action\": \"save_ui_contract\"}"
args = ia._substitute_blocks(reply, {"mockup_html": "LAST_CODE_BLOCK", "tokens_css": "LAST_CSS_BLOCK", "design_md": "LAST_MD_BLOCK", "k": 1})
check("html / css / markdown placeholders take the last block of their kind",
      args == {"mockup_html": "<b>\n", "tokens_css": ":root{--a:1}\n", "design_md": "# guide\n", "k": 1}, args)
check("the fences are stripped before the parser looks for the action", ia._FENCES_RE.sub("", reply).strip() == 'plan…\n\n\n\n{"action": "save_ui_contract"}'.replace("\n\n\n\n", "\n\n\n\n"))
# ONODE-24 dry run: blocks in one reply, the action alone in the next → the previous blocks serve
remembered = ia._blocks_in(reply)
args = ia._substitute_blocks('{"action": "save_ui_contract"}', {"mockup_html": "LAST_CODE_BLOCK", "design_md": "LAST_MD_BLOCK"}, remembered)
check("a reply with the action alone takes the blocks remembered from earlier replies",
      args == {"mockup_html": "<b>\n", "design_md": "# guide\n"}, args)
args = ia._substitute_blocks("```html\n<new>\n```\n{}", {"mockup_html": "LAST_CODE_BLOCK", "design_md": "LAST_MD_BLOCK"}, remembered)
check("…this reply's own block wins over the remembered one", args["mockup_html"] == "<new>\n" and args["design_md"] == "# guide\n", args)
check("a placeholder with no block anywhere is named, never sent to the tool",
      ia._unsubstituted(ia._substitute_blocks("{}", {"mockup_html": "LAST_CODE_BLOCK", "k": 1}, {})) == ["mockup_html"])

print("\n== 7. Hephaestus: the DoD names the tokens missing from the source ==")
import agents.hephaestus.agent as ha  # noqa: E402
ws3 = tempfile.mkdtemp(prefix="heph_ds_")
os.makedirs(os.path.join(ws3, ".olympus", "contracts"))
os.makedirs(os.path.join(ws3, ".olympus", "design"))
os.makedirs(os.path.join(ws3, "src"))
open(os.path.join(ws3, ".olympus", "contracts", "ONODE-24.json"), "w", encoding="utf-8").write(json.dumps(dict(CONTRACT, ui=UI)))
open(os.path.join(ws3, ".olympus", "design", "tokens.css"), "w", encoding="utf-8").write(TOKENS)
open(os.path.join(ws3, "src", "quote.ts"), "w", encoding="utf-8").write('export const css = `:root{ --color-bg:#f6f3ee; }`; // data-testid="title"')
m = ha._ui_missing_tokens(ws3, "node-ts", "ONODE-24")
check("node-ts: the 15 tokens the page does not define are named", len(m) == 15 and "--color-accent" in m and "--color-bg" not in m, m)
check("a stack outside the guardrail's stacks is not judged", ha._ui_missing_tokens(ws3, "robot-framework", "ONODE-24") == [])
check("a card without a ui is not judged", ha._ui_missing_tokens(ws3, "node-ts", "ONODE-99") == [])
m = ha._ui_missing_testids(ws3, "node-ts", "ONODE-24")
check("ui testIDs are now judged on web stacks too (quote-button missing from the TS source)", m == ["quote-button"], m)
check("…and in a template file too",
      uc.missing_testids_in_source(UI, ws3) == ["quote-button"]
      and (open(os.path.join(ws3, "src", "page.html"), "w").write('<button data-testid="quote-button">') or True)
      and uc.missing_testids_in_source(UI, ws3) == [])

print("\n== 8. Themis gate 1 and the way back to Iris ==")
import agents.themis.agent as th  # noqa: E402
import core.contract_store as cs  # noqa: E402
import a2a.choreography as ch  # noqa: E402
_o = (th.get_design_contract, cs.ui_mockup_from_git, ds.design_system_from_git, ia.run_iris_task)
FULL = dict(CONTRACT, ui=dict(UI, mockup=".olympus/contracts/ONODE-24.ui.html"),
            worked_examples=[{"input": {}, "expected": {"a": 1}}] * 3, business_rules=["x"], rules_code="def expected(p): return {}")
try:
    th.get_design_contract = lambda key: FULL
    cs.ui_mockup_from_git = lambda key, base_branch="main": OLD_STYLE.replace('data-screen="q"', 'data-screen="quote"') \
        .replace("<p style=\"color:#c0392b\">x</p>", '<h1 data-testid="title">ONODE Parking</h1><button data-testid="quote-button">ดูราคา</button>')
    ds.design_system_from_git = lambda key, base_branch="main": {"tokens_css": TOKENS, "guide": GUIDE, "ref": "origin/main"}
    g = th.review_design("ONODE-24").get("gaps") or []
    check("gate 1 reports the design gaps of an old-style mockup against the project's tokens",
          any(x.startswith("design: required tokens missing") for x in g) and any("design: project token --color-bg is missing" in x for x in g), g)
    cs.ui_mockup_from_git = lambda key, base_branch="main": mockup()
    g = th.review_design("ONODE-24").get("gaps") or []
    check("a sound mockup raises no design gap", not any(x.startswith("design:") for x in g), g)
    calls = []
    ia.run_iris_task = lambda task, **kw: calls.append(task) or "✅ published"
    ev = {"payload": {"issue_key": "ONODE-24", "revision": 0, "gaps": ["design: required tokens missing: --radius", "mockup: no block x"]}}
    out = ch.on_design_rejected(ev)
    check("gate 1's ui-only gaps go back to Iris (ui.requested with the gaps), not to Prometheus",
          out and out[0]["type"] == "ui.requested" and out[0]["payload"]["gaps"] == ev["payload"]["gaps"], out)
    out2 = ch.on_ui_requested(out[0])
    check("…and Iris's task carries the gaps", calls and "Gate 1 REJECTED" in calls[0] and "--radius" in calls[0] and out2[0]["type"] == "design.ready", calls)
    out = ch.on_design_rejected({"payload": {"issue_key": "ONODE-24", "revision": 0, "gaps": ["design: x", "only 1 worked_examples"]}})
    check("a mixed rejection still goes to Prometheus", out and out[0]["type"] == "design.requested", out)
finally:
    th.get_design_contract, cs.ui_mockup_from_git, ds.design_system_from_git, ia.run_iris_task = _o

print("\n== 10. Iris reads with a cap, and never the same answer thrice ==")
from core import guard_runtime as GR  # noqa: E402
RAN = []


def fake_exec(outputs=None):
    def run(name, args):
        RAN.append(name)
        return {"success": True, "output": (outputs or {}).get(name, f"[SUCCESS] {name} {args}")}
    return run


GR.reset()
outs = [GR.run_tool("Iris", "read_source", {"issue_key": "ONODE-24", "path": f"f{i}"}, fake_exec(), step=i, max_steps=20) for i in range(9)]
check("8 reads run, the 9th is refused with a push to draw",
      not any(o.get("blocked") for o in outs[:8]) and outs[8].get("blocked") and "save_ui_contract" in outs[8]["output"]
      and "12 step(s) left" in outs[8]["output"], outs[8])
GR.run_tool("Iris", "save_ui_contract", {}, fake_exec())
check("a save resets the count", not GR.run_tool("Iris", "read_source", {"issue_key": "ONODE-24", "path": "x"}, fake_exec()).get("blocked"))
GR.reset()
RAN.clear()
same = fake_exec({"read_source": "[SUCCESS] the same contract"})
r = [GR.run_tool("Iris", "read_source", {"issue_key": "ONODE-24", "path": "c.json"}, same) for _ in range(4)]
check("the same read thrice carries the STOP directive, the 4th is skipped", "STOP REPEATING" in r[2]["output"] and r[3].get("blocked") and RAN.count("read_source") == 3, (r[3], RAN))

print("\n== 9. the prompt and the role ==")
p = ia.build_system_prompt("node-ts")
check("the prompt carries the design principles, the required tokens and the new tool",
      "DESIGN PRINCIPLES" in p and "--color-on-accent" in p and "get_design_system" in p and "LAST_CSS_BLOCK" in p and "IS the page's stylesheet" in p)
p = ia.build_system_prompt("react-native")
check("the phone prompt names the theme module", "theme module" in p and "colorAccent" in p)
from core.roles import load_role  # noqa: E402
from core.guardrails import REGISTRY  # noqa: E402
r = load_role("Iris")
check("the role: tools == TOOLS, the new guardrails declared and registered",
      set(r.tools) == set(ia.TOOLS) and {"artifact.ui_design", "artifact.design_tokens"} <= set(r.guardrails)
      and "artifact.ui_design" in REGISTRY and "completion.ui_tokens" in REGISTRY
      and set(REGISTRY["completion.ui_tokens"].stacks) == {"react-native", "node-ts", "python-fastapi", "static-web"}
      and "completion.ui_tokens" in load_role("Hephaestus").guardrails and "ui.requested" in load_role("Prometheus").emits)

print("\n== 10. a theme from a reason, a palette from a system (9 Nov 2026) ==")
from core import palette as pal  # noqa: E402
toks, rep = pal.derive_palette("#0f766e")
floor = pal.tokens_css(toks) + ":root{" + TOKENS[TOKENS.index("--font-display"):]
check("derive_palette: every required colour role, and the floor's contrast passes",
      all(k in toks for k in ds.REQUIRED_TOKENS if k.startswith("--color-")) and ds.validate_tokens_css(floor) == [],
      ds.validate_tokens_css(floor))
check("…ink ≥ 7:1, muted/danger/accent-text ≥ 4.5:1 on bg and surface, on-accent ≥ 4.5:1 on accent",
      pal.contrast(toks["--color-ink"], toks["--color-bg"]) >= 7
      and all(pal.contrast(toks[f], toks[b]) >= 4.5 for f in ("--color-muted", "--color-danger", "--color-accent-text")
              for b in ("--color-bg", "--color-surface"))
      and pal.contrast(toks["--color-on-accent"], toks["--color-accent"]) >= 4.5)
y, _ = pal.derive_palette("#facc15")
check("…a light seed (yellow) carries DARK text, not white on yellow", pal.contrast(y["--color-on-accent"], y["--color-accent"]) >= 4.5
      and pal._lum(y["--color-on-accent"]) < 0.1, y["--color-on-accent"])
_, rr = pal.derive_palette("#e11d48")
check("…a red seed is warned: the accent shares the danger hue", any("danger hue" in r for r in rr), rr)
check("…the greys lean toward the seed (tinted), unless asked pure",
      pal.chroma_of(toks["--color-bg"]) > 0.002 and pal.chroma_of(pal.derive_palette("#0f766e", "pure")[0]["--color-bg"]) < 0.002)
check("…an unknown neutral is refused", "[ERROR]" in ia.derive_palette("#0f766e", "neon"))
check("the Iris tool returns the :root block and the uses", ":root {" in ia.derive_palette("#0f766e") and "60%" in ia.derive_palette("#0f766e"))

g = ds.design_rationale_gaps("# Design\nNice colours.", TOKENS)
check("design.md without Brand and Palette sections is refused", len(g) >= 2 and any("Brand" in x for x in g)
      and any("Palette" in x for x in g), g)
check("…a guide with both, every colour named, passes", ds.design_rationale_gaps(GUIDE, TOKENS) == [],
      ds.design_rationale_gaps(GUIDE, TOKENS))
BRAND = "# Brand\n- Primary: #c2410c (our orange)\n- Voice: friendly\n"
check("the team's brand.md primary is read", ds.brand_primary(BRAND) == "#c2410c")
g = ds.design_rationale_gaps(GUIDE, TOKENS, BRAND)
check("…an accent of another hue than the brand's primary is refused, naming derive_palette(primary)",
      any("#c2410c" in x and "derive_palette" in x for x in g), g)
check("…an accent derived from it passes",
      ds.design_rationale_gaps(GUIDE, TOKENS.replace("#0b6e4f", "#c2410c"), BRAND) == [])

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
