"""A page that already ships is drawn from what it shows (2 Jan 2027, DECO-86 / OLY-70).

DECO-86 was a LAYOUT card on decolens.app's home page. Twice Iris drew the page from imagination:
numbered step cards, a 2×2 grid of placeholder rooms, link words the page never had. The visual
review then compared the real page with that drawing, and the developer was sent to rebuild the
page to match — once all the way to the live site. Telling her "use the page's own words" did not
hold: a drawing from a description drifts.

Three things here, all read from the page as it RUNS on the project's QA deployment (main — a
candidate is never on QA while a design is drawn: one chain at a time), rendered by Playwright:

  snapshot(url, widths)   every data-testid element's visible text and box, every visible link, at
                          each width — what a person sees, JavaScript-filled lists included (the
                          HTML source of DecoLens's sample rooms is an empty <div>)
  brief(...)              that, as text, in Iris's first message: her starting point
  mockup_gaps(...)        at Iris's save (`artifact.ui_keeps_page`): a text inside a mockup element
                          the page never shows and the card never names is INVENTED; a text the
                          page shows inside a container the mockup also draws, and the mockup
                          lacks, is DROPPED. Both refused.

And what changes by itself on a page (a count, a price, a photo, a list of results):
  an element the ui marks `"dynamic": true` is left out of both comparisons and is MASKED in every
  screenshot (Artemis's spec passes `mask:` — tool.spec_fidelity), so a picture compares the layout
  around it, never its contents; a shown text may carry a placeholder — `เจอ {n} ชิ้นที่หาให้ได้` —
  `{n}` = a number, `{…}`/`{x}` = any words, asserted as a pattern, never as the example value
  (DECO-86 TC-008 expected "เจอ 3 ชิ้น" and the sample room found a different number).

No renderer (no Playwright on this machine) or no QA answer = no snapshot: the brief says so and
the save check gives no verdict — the developer's keeps_delivered_ui still guards the page itself.
`evals/test_live_page.py`.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Dict, List, Optional

DEFAULT_WIDTHS = (390, 768, 1366)
HEIGHT_OF = {390: 844, 768: 1024, 1366: 768}
_CACHE: Dict[str, tuple] = {}
CACHE_S = 600
PLACEHOLDER_RE = re.compile(r"\{[^{}\s]{1,12}\}")

_NODE = r"""
const { chromium } = require('playwright');
(async () => {
  const [url, widthsArg] = process.argv.slice(2);
  const browser = await chromium.launch();
  const out = {};
  try {
    for (const w of widthsArg.split(',').map(Number)) {
      const h = Number(process.env['H_' + w] || 900);
      const page = await browser.newPage({ viewport: { width: w, height: h } });
      await page.goto(url, { waitUntil: 'networkidle', timeout: 30000 });
      await page.waitForTimeout(600);
      out[w] = await page.evaluate(() => {
        // what a person can SEE: not display:none / visibility:hidden / opacity 0 anywhere up the tree,
        // a box of its own, inside the page (DECO-86 r12: a closed 3D-viewer overlay's buttons read as
        // the home screen's text through innerText)
        const vis = el => { const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0 || r.right <= 0 || r.bottom + scrollY <= 0 || r.left >= innerWidth) return false;
          const ok = el.checkVisibility ? el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
            : (s => s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0')(getComputedStyle(el));
          if (!ok) return false;
          // a sheet slid out of a clipping parent (transform + overflow:hidden) is not on screen
          for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
            const o = getComputedStyle(a); if (!/(hidden|clip)/.test(o.overflow + o.overflowX + o.overflowY)) continue;
            const b = a.getBoundingClientRect();
            if (r.top >= b.bottom - 1 || r.bottom <= b.top + 1 || r.left >= b.right - 1 || r.right <= b.left + 1) return false;
          }
          return true; };
        const seen = root => { const parts = []; const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
          let n; while ((n = walk.nextNode())) { const p = n.parentElement;
            if (p && !['SCRIPT','STYLE','TEMPLATE','NOSCRIPT'].includes(p.tagName) && n.textContent.trim() && vis(p))
              parts.push(n.textContent.trim()); }
          return parts.join('\n'); };
        const testids = {};
        for (const el of document.querySelectorAll('[data-testid]')) {
          const r = el.getBoundingClientRect();
          testids[el.dataset.testid] = { visible: vis(el), text: seen(el).slice(0, 1500),
            box: [Math.round(r.x), Math.round(r.y + scrollY), Math.round(r.width), Math.round(r.height)] };
        }
        const links = [...document.querySelectorAll('a[href]')].filter(vis)
          .map(a => [a.getAttribute('href'), (a.innerText || '').trim().slice(0, 160)]);
        const clone = document.body.cloneNode(true);
        clone.querySelectorAll('script,style,template,noscript').forEach(n => n.remove());
        clone.querySelectorAll('br').forEach(n => n.replaceWith('\n'));
        clone.querySelectorAll('p,div,li,section,h1,h2,h3,h4,button,a,span,b').forEach(n => n.append('\n'));
        return { testids, links, text: seen(document.body).slice(0, 20000),
                 all: (clone.textContent || '').slice(0, 60000) };
      });
      await page.close();
    }
  } finally { await browser.close(); }
  process.stdout.write(JSON.stringify(out));
})().catch(e => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


def _node_modules() -> Optional[str]:
    """A node_modules that has Playwright: the one design_system's renderer uses."""
    from core.design_system import _playwright_cli
    cli = _playwright_cli()
    if not cli:
        return None
    nm = os.path.join(cli[0], "node_modules")
    return nm if os.path.isdir(os.path.join(nm, "playwright")) else None


def snapshot(url: str, widths=DEFAULT_WIDTHS, runner=None) -> Optional[dict]:
    """{width: {"testids": {id: {visible, text, box}}, "links": [[href, text]], "text": str}} or None."""
    widths = tuple(sorted({int(w) for w in widths or DEFAULT_WIDTHS}))
    ck = f"{url}|{widths}"
    hit = _CACHE.get(ck)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    if runner:
        data = runner(url, widths)
    else:
        nm = _node_modules()
        if not nm:
            return None
        script = os.path.join(tempfile.mkdtemp(prefix="livepage_"), "snap.cjs")
        with open(script, "w", encoding="utf-8") as f:
            f.write(_NODE)
        env = dict(os.environ, NODE_PATH=nm, **{f"H_{w}": str(HEIGHT_OF.get(w, 900)) for w in widths})
        try:
            r = subprocess.run(["node", script, url, ",".join(map(str, widths))], env=env, capture_output=True,
                               text=True, encoding="utf-8", timeout=180)
        except Exception:  # noqa: BLE001
            return None
        if r.returncode != 0:
            return None
        try:
            data = {int(k): v for k, v in json.loads(r.stdout or "{}").items()}
        except ValueError:
            return None
    if data:
        _CACHE[ck] = (time.time(), data)
    return data or None


# ----------------------------------------------------------------- which page, which widths

def page_paths(contract: dict) -> List[str]:
    """The pages a card works on: its `GET /<path>` endpoints that are not an API."""
    out = []
    for e in (contract or {}).get("endpoints") or []:
        text = e if isinstance(e, str) else " ".join(str(e.get(k) or "") for k in ("method", "path")) \
            if isinstance(e, dict) else ""
        m = re.match(r"\s*GET\s+(/\S*)", str(text), re.I)
        if m and not m.group(1).startswith("/api"):
            out.append(m.group(1).split("?")[0])
    return list(dict.fromkeys(out))[:3]


def widths_for(contract: dict) -> tuple:
    """The viewport widths the card names (`1366px`, `390x844`, a state `desktop-1366`), else the default."""
    blob = json.dumps(contract or {}, ensure_ascii=False)
    found = {int(n) for n in re.findall(r"(?<!\d)(3[2-9]\d|[4-9]\d\d|1[0-9]\d\d|2[0-5]\d\d)\s*(?:px|x\d{3,4}|\b)", blob)
             if 320 <= int(n) <= 2560}
    found = {w for w in found if w in (320, 360, 375, 390, 414, 768, 820, 1024, 1280, 1366, 1440, 1536, 1920)}
    return tuple(sorted(found)) if found else DEFAULT_WIDTHS


def applies(issue_key: str, contract: dict) -> Optional[str]:
    """The QA base URL when this card works on a page that already runs there, else None."""
    from core.guardrails import REGISTRY
    try:
        from core.roles import stack_for, declared_project
        stack = stack_for("Hephaestus", issue_key)
        if stack not in (REGISTRY["artifact.ui_keeps_page"].stacks or ()):
            return None
        url = str(((declared_project(issue_key) or {}).get("deploy") or {}).get("url") or "").rstrip("/")
    except Exception:  # noqa: BLE001
        return None
    return url if url and page_paths(contract) else None


def page_snapshots(issue_key: str, contract: dict, runner=None) -> Dict[str, dict]:
    """{path: snapshot} for every page of the card that answers on QA."""
    base = applies(issue_key, contract)
    if not base:
        return {}
    out = {}
    for p in page_paths(contract):
        snap = snapshot(base + p, widths_for(contract), runner=runner)
        if snap:
            out[p] = snap
    return out


# ----------------------------------------------------------------- text helpers

def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def has_placeholder(text: str) -> bool:
    return bool(PLACEHOLDER_RE.search(str(text or "")))


def placeholder_regex(text: str) -> str:
    """`เจอ {n} ชิ้น` → `เจอ\\s*\\d+\\s*ชิ้น` (a number); `{…}`/`{x}` → any words."""
    parts, last = [], 0
    for m in PLACEHOLDER_RE.finditer(text):
        parts.append(re.escape(_norm(text[last:m.start()])).replace(r"\ ", r"\s*"))
        parts.append(r"\s*\d[\d,.]*\s*" if m.group(0) in ("{n}", "{N}", "{count}", "{price}") else r"\s*.+?\s*")
        last = m.end()
    parts.append(re.escape(_norm(text[last:])).replace(r"\ ", r"\s*"))
    return "".join(parts)


def _squash(s: str) -> str:
    """Whitespace out: a mockup draws `<span>1</span><span>เตรียม…</span>` on one line where the page
    breaks it; the words are the same."""
    return re.sub(r"\s+", "", str(s or ""))


def _matches(text: str, haystack: str) -> bool:
    t = _norm(text)
    if not t:
        return True
    hay = _squash(haystack)
    if has_placeholder(t):
        return re.search(placeholder_regex(_squash(t)), hay) is not None
    return _squash(t) in hay


def dynamic_ids(ui: dict) -> set:
    out = set()
    for s in (ui or {}).get("screens") or []:
        for e in (s.get("elements") or []) if isinstance(s, dict) else []:
            if isinstance(e, dict) and e.get("dynamic") is True and e.get("testID"):
                out.add(str(e["testID"]))
    return out


_EDGE = " ·•|/–—-:,›»"


def _lines(text: str) -> List[str]:
    """A block's visible text as runs a person reads (one per line, ≥2 letters, separators trimmed)."""
    return [r for r in (_norm(x).strip(_EDGE) for x in str(text or "").splitlines())
            if len(r) >= 2 and re.search(r"[A-Za-z\u0E00-\u0E7F]", r)]


# ----------------------------------------------------------------- Iris's starting point

def brief(snaps: Dict[str, dict], ui: dict = None, cap: int = 12000) -> str:
    if not snaps:
        return ""
    out = ["THIS PAGE ALREADY SHIPS — draw it from what it shows, not from a description. Below is the page "
           "as it runs on QA (main), rendered at each width the card names: every element with a data-testid "
           "— its box [x, y, width, height] and the text a person reads in it — and the links. Your mockup "
           "keeps this content word for word and these testIDs; it changes only what the card asks for "
           "(usually the arrangement at some widths). A text inside a mockup element that the page does not "
           "show and the card does not name is refused at save as INVENTED; a text the page shows inside a "
           "container your mockup also draws, and the mockup lacks, is refused as DROPPED. Content that "
           "changes by itself (a count, a price, a photo, a list of results) → mark that element "
           "\"dynamic\": true in the ui, and write a shown text that carries a value with a placeholder: "
           "`เจอ {n} ชิ้นที่หาให้ได้` ({n} = a number, {…} = any words)."]
    for path, snap in snaps.items():
        widest = snap[max(snap)]
        reads = _lines(widest.get("text"))[:45]
        if reads:
            out.append(f"\n  {path} — what a person reads at load, top to bottom ({max(snap)}px):\n    "
                       + "\n    ".join(reads))
        texts = {tid: " / ".join(_lines(v.get("text"))[:4])[:140]
                 for tid, v in (widest.get("testids") or {}).items() if v.get("visible")}
        out.append(f"\n  {path} — each element's text ({max(snap)}px):\n" + "\n".join(
            f"    {tid} — {t}" for tid, t in sorted(texts.items()) if t))
        links = "; ".join(f"{t or '(no text)'} → {h}" for h, t in (widest.get("links") or [])[:14])
        if links:
            out.append(f"    links: {links}")
        for w in sorted(snap):
            d = snap[w]
            boxes = [f"{tid} {v.get('box')}" for tid, v in
                     sorted((d.get("testids") or {}).items(), key=lambda kv: (kv[1].get("box") or [0, 0])[1])
                     if v.get("visible")]
            out.append(f"  {path} at {w}px — boxes [x, y, width, height]: " + "; ".join(boxes[:40]))
    text = "\n".join(out)
    return text if len(text) <= cap else text[:cap] + "\n  … (cut)"


# ----------------------------------------------------------------- the save check

def _mockup_blocks(html: str) -> Dict[str, str]:
    """{data-testid: visible text inside it} of a static mockup (nested ids each get their own)."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        VOID = {"br", "img", "input", "meta", "link", "hr", "source", "wbr", "area", "col", "embed"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.stack, self.blocks, self.skip = [], {}, 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "template"):
                self.skip += 1
            if tag in self.VOID:
                if tag == "br":
                    self.handle_data("\n")
                return
            tid = dict(attrs).get("data-testid")
            self.stack.append((tag, tid))
            if tid:   # the same id drawn in several states: each occurrence is its own run
                self.blocks[tid] = self.blocks.get(tid, "") + "\n"
            if tag in ("p", "div", "li", "section", "h1", "h2", "h3", "h4", "button", "a"):
                self.handle_data("\n")

        def handle_endtag(self, tag):
            if tag in ("script", "style", "template"):
                self.skip = max(0, self.skip - 1)
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break
            if tag in ("p", "div", "li", "section", "h1", "h2", "h3", "h4", "button", "a"):
                self.handle_data("\n")

        def handle_data(self, data):
            if self.skip:
                return
            for _tag, tid in self.stack:
                if tid:
                    self.blocks[tid] += data

    p = P()
    p.feed(str(html or ""))
    return p.blocks


def _contract_text(contract: dict) -> str:
    c = {k: v for k, v in (contract or {}).items() if k not in ("ui", "obligation_ids")}
    return _norm(json.dumps(c, ensure_ascii=False))


def mockup_gaps(mockup_html: str, ui: dict, snaps: Dict[str, dict], contract: dict) -> List[str]:
    if not snaps:
        return []
    dyn = dynamic_ids(ui)
    # INVENTED = the page never has it, on any of its screens (a screen hidden at load still counts);
    # DROPPED = what a person sees at load
    page_all = _norm(" ".join((d.get("all") or "") + " " + (d.get("text") or "")
                              for snap in snaps.values() for d in snap.values()))
    page_box: Dict[str, str] = {}
    for snap in snaps.values():
        for d in snap.values():
            for tid, v in (d.get("testids") or {}).items():
                if v.get("visible"):
                    page_box[tid] = page_box.get(tid, "") + "\n" + str(v.get("text") or "")
    # a dynamic element's text, and everything inside it on the page, is data
    dyn_page = " ".join(_norm(page_box.get(t, "")) for t in dyn)
    blocks = _mockup_blocks(mockup_html)
    ctext = _contract_text(contract)
    invented, dropped, seen = [], [], set()
    for tid, text in blocks.items():
        if tid in dyn:
            continue
        own = text
        for d in dyn:
            if blocks.get(d, "").strip():
                own = own.replace(blocks[d], " ")
        for run in _lines(own):
            if run in seen or _matches(run, page_all) or _matches(run, ctext) or (dyn_page and _matches(run, dyn_page)):
                continue
            seen.add(run)
            invented.append(f"'{run}' (in {tid})")
    for tid, ptext in page_box.items():
        if tid in dyn or tid not in blocks:
            continue
        everything = _norm(" ".join(blocks.values()))
        for run in _lines(ptext):
            if run in seen or (dyn_page and _matches(run, dyn_page)):
                continue
            if _matches(run, everything) or _matches(run, ctext):
                continue
            seen.add(run)
            dropped.append(f"'{run}' (in {tid})")
    gaps = []
    if invented:
        gaps.append("INVENTED — your mockup shows text the page does not show and the card does not name: "
                    + "; ".join(invented[:12])
                    + ". Use the page's own words (the brief above), or mark a container whose content changes "
                      "by itself \"dynamic\": true")
    if dropped:
        gaps.append("DROPPED — the page shows these inside a container your mockup also draws, and the mockup "
                    "lacks them: " + "; ".join(list(dict.fromkeys(dropped))[:12])
                    + ". Keep them, word for word — the card changes the layout, not the content")
    return gaps


# ----------------------------------------------------------------- QA's side

def spec_mask_gaps(spec_text: str, ui: dict) -> List[str]:
    """A Playwright spec that photographs a screen with dynamic elements masks them, and asserts a
    placeholder text as a pattern (tool.spec_fidelity reads these)."""
    dyn = sorted(dynamic_ids(ui))
    gaps = []
    if dyn and "screenshot(" in spec_text:
        missing = [t for t in dyn if t in _screen_ids(ui) and f"'{t}'" not in _mask_args(spec_text)
                   and f'"{t}"' not in _mask_args(spec_text)]
        if missing:
            gaps.append(f"page.screenshot(...) must mask the ui's dynamic elements so a picture compares the "
                        f"layout, not their contents: mask: [{', '.join(f'page.getByTestId({t!r})' for t in missing)}]")
    for t in sorted(shown_placeholders(ui)):
        if any(q + t + q in spec_text for q in ("'", '"', "`")):
            gaps.append(f"{t!r} carries a placeholder — assert it with a RegExp (e.g. /{placeholder_regex(t)}/), "
                        f"never the literal text")
    return gaps


def _screen_ids(ui: dict) -> set:
    from core.ui_contract import testids
    return testids(ui)


def _mask_args(spec_text: str) -> str:
    return " ".join(m.group(1) for m in re.finditer(r"mask\s*:\s*\[(.*?)\]", spec_text, re.S))


def shown_placeholders(ui: dict) -> set:
    from core.ui_contract import shown_texts, dynamic_labels
    return {t for t in shown_texts(ui) if has_placeholder(t)} | dynamic_labels(ui)


def fingerprint(snaps: Dict[str, dict]) -> str:
    return hashlib.sha256(json.dumps(snaps, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
