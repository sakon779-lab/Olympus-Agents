"""The fifth ExpectedResult form: what a page LOOKS like at one screen size (2 Jan 2027, DECO-86).

DecoLens's first card was a layout: "at 1366×768 the app is wider than 390 px and nothing scrolls
sideways; at 320 px every header button is inside the screen". None of the four forms could say it
(JSON / HTML contains / Screen shows / SQL), so the test designer read fifteen other projects' specs
looking for one and ran out of steps without writing a row. A missing verb, not a missing ability.

A layout row names ONE viewport in its Steps and a list of checks a browser can measure:

    Steps:          Viewport 1366x768; open /; click 'sample-room-1'
    ExpectedResult: Layout ['no horizontal scroll', "'app-shell' width > 390",
                            "'result-photo' beside 'result-list'", "'page' background #FFF9F2"]

Elements are `data-testid`s — the ids the card's `ui` declares — or `page` (the document body).
The vocabulary is small on purpose: every check has exactly one way to measure it in Playwright,
so the spec cannot quietly test something weaker than the row (Artemis's fidelity reads the same
parser). Pure functions, no I/O.
"""
import re
from typing import List, Optional, Tuple

LAYOUT_RE = re.compile(r"Layout\s*\[", re.IGNORECASE)
VIEWPORT_RE = re.compile(r"\bViewport\s+(\d{3,4})\s*[x×]\s*(\d{3,4})\b", re.IGNORECASE)
_ID = r"'([a-z0-9][a-z0-9-]*|page)'"
# (kind, pattern) — each check's one meaning; the Playwright twin is in MEASURE below
CHECKS = [
    ("no-hscroll", re.compile(r"^(?:'page'\s+)?no horizontal scroll$", re.IGNORECASE)),
    ("inside", re.compile(rf"^{_ID} inside viewport$", re.IGNORECASE)),
    ("margin", re.compile(rf"^{_ID} at least (\d+) ?px from each side$", re.IGNORECASE)),
    ("width", re.compile(rf"^{_ID} width (>=|<=|>|<) ?(\d+)$", re.IGNORECASE)),
    ("beside", re.compile(rf"^{_ID} beside {_ID}$", re.IGNORECASE)),
    ("above", re.compile(rf"^{_ID} above {_ID}$", re.IGNORECASE)),
    ("background", re.compile(rf"^{_ID} background (#[0-9A-Fa-f]{{6}})$", re.IGNORECASE)),
    ("visible", re.compile(rf"^{_ID} visible$", re.IGNORECASE)),
]
VOCABULARY = ["'no horizontal scroll'", "\"'<id>' inside viewport\"", "\"'<id>' at least <N>px from each side\"",
              "\"'<id>' width > <N>\" (or >=, <, <=)", "\"'<a>' beside '<b>'\"", "\"'<a>' above '<b>'\"",
              "\"'<id>' background #RRGGBB\"", "\"'<id>' visible\""]
# how Artemis measures each kind — the spec must carry the marker (core.layout_checks.spec_gaps)
MEASURE = {
    "no-hscroll": "scrollWidth",            # document.documentElement.scrollWidth <= innerWidth
    "inside": "boundingBox",
    "margin": "boundingBox",
    "width": "boundingBox",
    "beside": "boundingBox",
    "above": "boundingBox",
    "background": "backgroundColor",         # getComputedStyle(el).backgroundColor
    "visible": "toBeVisible",
}


def is_layout(expected) -> bool:
    return isinstance(expected, str) and bool(LAYOUT_RE.search(expected))


def viewports(steps) -> List[Tuple[int, int]]:
    return [(int(w), int(h)) for w, h in VIEWPORT_RE.findall(steps or "")]


def _items(expected: str) -> Optional[List[str]]:
    """The checks inside Layout [...], split on commas outside quotes; None when the list does not
    close. Both spellings are read: each check quoted whole (`"'app' width > 390"`) and — the way
    the test designer wrote it on her first try (DECO-86) — only the ids quoted
    (`'app' width > 390, 'page' no horizontal scroll`)."""
    m = LAYOUT_RE.search(expected or "")
    if not m:
        return None
    rest = expected[m.end():]
    items, buf, quote = [], "", None
    for c in rest:
        if quote:
            buf += c
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            buf += c
        elif c == ",":
            items.append(buf)
            buf = ""
        elif c == "]":
            items.append(buf)
            out = []
            for it in (x.strip() for x in items):
                if not it:
                    continue
                if len(it) >= 2 and it[0] == it[-1] == '"':
                    it = it[1:-1].strip()
                elif len(it) >= 2 and it[0] == it[-1] == "'" and "'" not in it[1:-1]:
                    it = it[1:-1].strip()
                out.append(it)
            return out
        else:
            buf += c
    return None


def parse(expected: str) -> List[dict]:
    """[{kind, ids, op?, n?, color?, text}] for each check; a check outside the vocabulary has
    kind None. [] when there is no Layout list."""
    items = _items(expected) or []
    out = []
    for text in items:
        for kind, rx in CHECKS:
            m = rx.match(text)
            if not m:
                continue
            g = m.groups()
            d = {"kind": kind, "text": text, "ids": []}
            if kind in ("inside", "visible"):
                d["ids"] = [g[0]]
            elif kind == "margin":
                d["ids"], d["n"] = [g[0]], int(g[1])
            elif kind == "width":
                d["ids"], d["op"], d["n"] = [g[0]], g[1], int(g[2])
            elif kind in ("beside", "above"):
                d["ids"] = [g[0], g[1]]
            elif kind == "background":
                d["ids"], d["color"] = [g[0]], g[1].upper()
            out.append(d)
            break
        else:
            out.append({"kind": None, "text": text, "ids": []})
    return out


def row_problems(steps: str, expected: str, declared_ids=None) -> List[str]:
    """What is wrong with a Layout row, in words the test designer can act on. `declared_ids` =
    the testids the card's ui declares (None = the card has no ui; ids are not judged)."""
    probs = []
    vps = viewports(steps)
    if not vps:
        probs.append("a Layout row runs at ONE screen size: its Steps start with `Viewport <W>x<H>` "
                     "(e.g. `Viewport 1366x768; open /`)")
    elif len(set(vps)) > 1:
        probs.append(f"a Layout row runs at ONE screen size and its Steps name {len(set(vps))} "
                     f"({', '.join(f'{w}x{h}' for w, h in sorted(set(vps)))}) — one row per viewport")
    items = _items(expected)
    if items is None:
        probs.append("`Layout [` is never closed with `]`")
        return probs
    if not items:
        probs.append("`Layout []` checks nothing — list what the browser must measure")
    checks = parse(expected)
    bad = [c["text"] for c in checks if c["kind"] is None]
    if bad:
        probs.append(f"check(s) {bad} are not in the layout vocabulary — each check must be one of: "
                     + ", ".join(VOCABULARY) + " (ids are data-testid values, or 'page' for the body)")
    if declared_ids is not None:
        unknown = sorted({i for c in checks for i in c["ids"] if i != "page"} - set(declared_ids))
        if unknown:
            probs.append(f"element id(s) {unknown} are not testIDs the contract's ui declares "
                         f"(declared: {sorted(declared_ids)}) — use Iris's ids verbatim, or 'page'")
    return probs


def spec_gaps(test_source: str, steps: str, expected: str) -> List[str]:
    """What a Playwright test for this row leaves unmeasured: the viewport it must set and, per
    check kind, the one measurement that proves it. Text-level — the same depth as the other
    fidelity checks, enough to catch a test that never sets the size or never measures."""
    gaps = []
    src = test_source or ""
    for w, h in sorted(set(viewports(steps))):
        if not re.search(rf"\b{w}\b[^\n]{{0,40}}\b{h}\b", src):
            gaps.append(f"sets viewport {w}x{h} (setViewportSize / test.use({{ viewport }}))")
    for c in parse(expected):
        if c["kind"] and MEASURE[c["kind"]] not in src:
            gaps.append(f"measures `{c['text']}` ({MEASURE[c['kind']]})")
        for i in c["ids"]:
            if i != "page" and i not in src:
                gaps.append(f"finds '{i}' (getByTestId)")
    return list(dict.fromkeys(gaps))
