# -*- coding: utf-8 -*-
"""A screenshot against its test row — read by the VLM, judged by code (6 Nov 2026).

Why: ONODE-24's first baselines showed the buy button on every error screen. Every machine gate
was green (the unit test saw `hidden=true`, the reviewer read the code, the spec asserted the
attribute), and only a person opening the pictures saw it. Since the contract can now say what a
state HIDES (`ui.states[].hides` → `Screen hides [...]` in the CSV), a picture can be checked
against its row: every `Screen shows` text must be visible in it, no `Screen hides` text may be.

The VLM (core/vlm_client — DeepSeek vision, the same reader Apollo uses for attached mockups) is
asked ONE narrow question — which of these exact texts can you see — and answers JSON; the verdict
is computed here, never by the model. Fail-open is NOT the rule for a review: when the VLM cannot
answer, the picture is `unreviewed` (ok=None) and a person decides, so an outage never approves.

    review_shot(png_path, shows, hides)              -> one verdict
    review_baselines(workspace, rels, expectations)   -> one verdict per proposed baseline
    report(verdicts)                                  -> lines for a tool result / PR comment
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Dict, List, Optional

logger = logging.getLogger("VisualReview")

PROMPT = """You are checking ONE screenshot of an app screen against a test case.
Below is a JSON list of exact texts. For EACH text decide whether it is rendered and legible on the screen
in this screenshot. Thai stays Thai, English stays English; match the text exactly as written (a text is
visible only if those exact words appear on the screen, in any size or colour). A placeholder in braces stands
for a value that changes: {n} = any number, {…} or {x} = any words — "เจอ {n} ชิ้น" is visible when the screen
shows "เจอ 5 ชิ้น".
Answer with JSON ONLY, no prose, of the form {"visible": [...], "not_visible": [...]} — every text from
the list appears in exactly one of the two arrays, copied verbatim.
Texts: %s"""

_CASE_RE = re.compile(r"(TC-\d{3})\.png$", re.I)


def _parse(raw: str) -> Optional[dict]:
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    vis = obj.get("visible")
    nv = obj.get("not_visible")
    if not isinstance(vis, list) or not isinstance(nv, list):
        return None
    return {"visible": [str(t) for t in vis], "not_visible": [str(t) for t in nv]}


def _reads() -> int:
    """How many times the VLM reads one picture before a verdict (odd, 1..7). ONODE-53 (9 Nov 2026):
    three byte-identical pictures got different verdicts in one round at temperature 0.1. One read
    is a coin the gate flips; a majority of three is the gate's answer. The first two reads agreeing
    settle it, so the usual cost is two calls."""
    try:
        n = int(os.getenv("VISUAL_REVIEW_READS", "3"))
    except ValueError:
        n = 3
    n = max(1, min(7, n))
    return n if n % 2 else n + 1


def _majority(read, n: int, key) -> tuple:
    """Call `read()` until the readable answers' `key` has a strict majority of `n`, or `n` calls.
    -> (winning key | None, the answers that voted for it, every readable answer)."""
    answers = []
    for _ in range(n):
        a = read()
        if a is not None:
            answers.append(a)
        votes = {}
        for x in answers:
            votes.setdefault(key(x), []).append(x)
        for k, group in votes.items():
            if len(group) > n // 2:
                return k, group, answers
    return None, [], answers


def review_shot(png_path: str, shows: List[str], hides: List[str]) -> dict:
    """{"ok": True|False|None, "missing": [shows not seen], "forbidden": [hides seen],
    "error": str|None, "raw": str}. ok=None = unreviewed (no expectations, or the VLM could not
    answer) — never a pass."""
    from core.live_page import has_placeholder
    shows = [t for t in shows or [] if not has_placeholder(t)]  # a value that changes: the test asserts its pattern
    texts = list(dict.fromkeys([t for t in list(shows or []) + list(hides or []) if t]))
    if not texts:
        return {"ok": None, "missing": [], "forbidden": [], "error": "no screen expectations", "raw": ""}
    try:
        with open(png_path, "rb") as f:
            data = f.read()
    except OSError as e:
        return {"ok": None, "missing": [], "forbidden": [], "error": f"cannot read {png_path}: {e}", "raw": ""}
    from core.vlm_client import describe_image
    raws: List[str] = []

    def read():
        raw = describe_image(data, PROMPT % json.dumps(texts, ensure_ascii=False)) or ""
        raws.append(raw)
        parsed = _parse(raw)
        if parsed is None:
            return None
        visible = set(parsed["visible"])
        return ([t for t in shows or [] if t not in visible], [t for t in hides or [] if t in visible])

    n = _reads()
    won, _group, answers = _majority(read, n, key=lambda a: (tuple(a[0]), tuple(a[1])))
    last = (raws[-1] if raws else "")[:300]
    if not answers:
        logger.warning(f"visual review: the VLM gave no readable answer for {os.path.basename(png_path)}")
        return {"ok": None, "missing": [], "forbidden": [], "error": "the VLM gave no readable answer", "raw": last}
    if won is None:
        # no reading won a majority: unreviewed, flagged for a person, never a pass
        split = f"the VLM's {len(answers)} reading(s) disagreed with each other"
        logger.warning(f"visual review: {os.path.basename(png_path)}: {split}")
        return {"ok": None, "missing": [], "forbidden": [], "error": split, "raw": last, "reads": len(raws)}
    missing, forbidden = list(won[0]), list(won[1])
    return {"ok": not missing and not forbidden, "missing": missing, "forbidden": forbidden, "error": None,
            "raw": last, "reads": len(raws)}


def review_baselines(workspace: str, rels: List[str], expectations: Dict[str, dict]) -> List[dict]:
    """One verdict per proposed baseline (`baselines/<svc>/<KEY>-<CaseID>.png`), judged against
    the row's `screen` / `screen_hides` (core expectations as agents/artemis `_csv_expectations`
    returns them). A picture whose row has no screen expectations is `unreviewed`."""
    out = []
    for rel in rels:
        m = _CASE_RE.search(rel)
        case = m.group(1).upper() if m else None
        want = expectations.get(case) if case else None
        if not want:
            out.append({"rel": rel, "case": case, "ok": None, "missing": [], "forbidden": [],
                        "error": "no CSV row with screen expectations", "raw": ""})
            continue
        v = review_shot(os.path.join(workspace, rel), want.get("screen") or [], want.get("screen_hides") or [])
        out.append(dict(v, rel=rel, case=case))
    return out


def report(verdicts: List[dict]) -> List[str]:
    lines = []
    for v in verdicts:
        name = v.get("case") or os.path.basename(v.get("rel") or "?")
        if v.get("ok") is True:
            lines.append(f"✅ {name}: shows what the row says, hides what it hides")
        elif v.get("ok") is False:
            why = []
            if v.get("forbidden"):
                why.append(f"shows {v['forbidden']} which the row says the screen HIDES")
            if v.get("missing"):
                why.append(f"does not show {v['missing']} which the row says it shows")
            lines.append(f"⛔ {name}: the picture " + " and ".join(why))
        else:
            lines.append(f"⚠️ {name}: unreviewed — {v.get('error')}")
    return lines



# ─────────────────────────────── the picture against the DESIGN (ONODE-50, 9 Nov 2026) ─────
# ONODE-50's three baselines showed "plate is required" and the purchase result as plain run-on
# text under the button, where Iris's mockup has a red-tinted error box and a success card with
# labelled fields. The text review passed (every word was on the screen), the pictures were merged
# as the reference, and only a person opening them saw a page that did not follow its design.
# The real screenshot is now put beside the mockup's SAME state and the VLM is asked how the
# screen is BUILT — never about the data; the verdict is the code's, from its JSON.
FIDELITY_PROMPT = """Two screenshots side by side. LEFT = the designer's approved mockup of ONE screen state.
RIGHT = the real app in the same state. Sample data may differ (names, numbers, ids, plates) and spacing may
differ slightly: IGNORE both. The LEFT side may carry a small annotation label naming the state (e.g.
"STATE: ERROR:NETWORK") — that is a note on the mockup, not part of the screen: IGNORE it too. A solid
magenta or grey block on the RIGHT is live content masked on purpose (a photo, a price, a list of results):
compare only its position and size, never what is inside it, nor how many items a list or grid holds.
Compare how the screen is BUILT, point by point:
1. how a message (error, success, notice) is presented — a coloured box/banner/card, or plain text
2. how a result is laid out — a card or grid of labelled fields, or one run-on line of text
3. colour roles — the same kind of element uses the same colour (accent button, danger message, success card)
4. components present on one side and missing on the other (a box, a card, a badge, a heading, a form)
Answer with JSON ONLY: {"matches": true|false, "differences": ["LEFT: <what the design has> / RIGHT: <what the app has>", ...]}
"matches" is false when ANY of points 1-4 differs. Leave "differences" empty when it matches."""


ARRANGEMENT_PROMPT = """Two screenshots side by side. LEFT = the designer's mockup of ONE screen state.
RIGHT = the real app in the same state. The page ALREADY SHIPS and this card changes its ARRANGEMENT only: the
app keeps its own look. So IGNORE every difference of look — borders, card boxes vs plain rows, fills, colours,
icons, badge styles, fonts, emoji, shadows, rounded corners — and sample data (names, numbers, photos, how many
items a list or grid holds). The LEFT side may carry a small state label: IGNORE it. A solid magenta or grey
block on the RIGHT is live content masked on purpose: compare only its position and size.
Compare only how the screen is ARRANGED:
1. columns — how many, and which sections sit side by side vs stacked
2. order — which section comes above / before which
3. width — whether the content spans the screen or sits in a narrow column, and the margins at the sides
4. a whole section present on one side and missing on the other (not a difference of its styling)
Answer with JSON ONLY: {"matches": true|false, "differences": ["LEFT: <arrangement in the design> / RIGHT: <in the app>", ...]}
"matches" is false when ANY of points 1-4 differs. Leave "differences" empty when it matches."""


def state_for_case(ui: dict, covers: List[str], shows: List[str] = ()) -> Optional[str]:
    ref = state_ref_for_case(ui, covers, shows)
    return ref[0] if ref else None


def state_ref_for_case(ui: dict, covers: List[str], shows: List[str] = ()) -> Optional[tuple]:
    """(state name, nth) — nth = which of the mockup's sections with that name, in screen order. DECO-86
    r14: three screens each had a 'desktop-1366' state and the review rendered all three stacked."""
    st = _state_for_case(ui, covers, shows)
    if st is None:
        return None
    name = str(st.get("name") or "")
    same = [s for screen in (ui or {}).get("screens") or [] for s in screen.get("states") or []
            if isinstance(s, dict) and str(s.get("name") or "") == name]
    return (name, next((i for i, s in enumerate(same) if s is st), 0)) if name else None


_WIDTH_IN_NAME = re.compile(r"(?<!\d)(\d{3,4})(?!\d)")


def width_for(state: str, viewport: Optional[tuple] = None) -> tuple:
    """The width a mockup state is drawn at: the row's `Viewport WxH`, else a width in the state's name
    (phone-320, desktop-1366), else 1280. r14 drew the phone-320 state at 1280 and called the app narrow."""
    if viewport and viewport[0]:
        return int(viewport[0]), int(viewport[1] or 720)
    m = _WIDTH_IN_NAME.search(state or "")
    if m and 280 <= int(m.group(1)) <= 2560:
        w = int(m.group(1))
        return w, (844 if w < 600 else 1024 if w < 1000 else 768)
    return 1280, 720


def _state_for_case(ui: dict, covers: List[str], shows: List[str] = ()) -> Optional[dict]:
    """The ui state a row proves: the first state whose `when` id the row's Covers cite; else the
    state whose `shows` holds most of the row's `Screen shows` texts (ONODE-50 TC-013 covers B12
    while its state is tied to X11 — the same screen, reached by the rule it proves)."""
    want = {c.strip().upper() for c in covers or [] if c.strip()}
    states = [st for screen in (ui or {}).get("screens") or [] for st in screen.get("states") or []
              if isinstance(st, dict)]
    for st in states:
        whens = {w.strip().upper() for w in re.split(r"[,\s]+", str(st.get("when") or "")) if w.strip()}
        if whens & want:
            return st if st.get("name") else None
    texts = [t for t in shows or [] if t]
    if not texts:
        return None
    scored = sorted(((sum(1 for t in texts if t in (st.get("shows") or [])), i, st) for i, st in enumerate(states)),
                    key=lambda x: (-x[0], x[1]))
    if scored and scored[0][0] >= max(1, (len(texts) + 1) // 2):
        return scored[0][2] if scored[0][2].get("name") else None
    return None


def render_state(mockup_html: str, state: str, png_path: str, width: int = 1280, height: int = 720,
                 nth: int = 0) -> bool:
    """Render ONLY the mockup's nth `<section data-state="<state>">` (every other state hidden)."""
    if not mockup_html or f'data-state="{state}"' not in mockup_html:
        return False
    marker = f'data-state="{state}"'
    parts = mockup_html.split(marker)
    if len(parts) > 2:   # the same state name on several screens: keep the nth, rename the others
        nth = nth if 0 <= nth < len(parts) - 1 else 0
        mockup_html = parts[0] + "".join(
            (marker if i == nth else f'data-state="{state}--other-screen"') + p for i, p in enumerate(parts[1:]))
    style = ('<style>[data-state]:not([data-state="%s"]){display:none!important}'
             '[data-state="%s"]{display:block!important}</style>') % (state, state)
    html = mockup_html.replace("</head>", style + "</head>", 1) if "</head>" in mockup_html else style + mockup_html
    import tempfile
    tmp = os.path.join(tempfile.mkdtemp(prefix="mockstate_"), "state.html")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    from core.design_system import render
    return render(tmp, png_path, width=width, height=height)


def side_by_side(left_png: str, right_png: str) -> Optional[bytes]:
    try:
        from PIL import Image
        import io as _io
        a, b = Image.open(left_png).convert("RGB"), Image.open(right_png).convert("RGB")
        h = max(a.height, b.height)
        out = Image.new("RGB", (a.width + b.width + 24, h), (128, 128, 128))
        out.paste(a, (0, 0))
        out.paste(b, (a.width + 24, 0))
        buf = _io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"side_by_side failed: {e}")
        return None


def _parse_fidelity(raw: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("matches"), bool):
        return None
    diffs = obj.get("differences") if isinstance(obj.get("differences"), list) else []
    return {"matches": obj["matches"], "differences": [str(d) for d in diffs][:6]}


def design_fidelity(shot_png: str, mockup_html: str, state: str, arrangement: bool = False, nth: int = 0,
                    viewport: Optional[tuple] = None) -> dict:
    """{"ok": True|False|None, "differences": [...], "error"}. ok=None = not judged (no mockup state,
    no renderer, VLM silent) — reported, never a pass."""
    import tempfile
    mock_png = os.path.join(tempfile.mkdtemp(prefix="mockshot_"), "mock.png")
    w, h = width_for(state, viewport)
    if not render_state(mockup_html, state, mock_png, width=w, height=h, nth=nth):
        return {"ok": None, "differences": [], "error": f"the mockup has no renderable state {state!r}"}
    pair = side_by_side(mock_png, shot_png)
    if not pair:
        return {"ok": None, "differences": [], "error": "could not compose the comparison image"}
    from core.vlm_client import describe_image
    calls = []

    def read():
        calls.append(1)
        parsed = _parse_fidelity(describe_image(pair, ARRANGEMENT_PROMPT if arrangement else FIDELITY_PROMPT) or "")
        if parsed is None:
            return None
        ok = parsed["matches"] or not parsed["differences"]
        return {"ok": ok, "differences": [] if ok else parsed["differences"]}

    won, group, answers = _majority(read, _reads(), key=lambda a: a["ok"])
    if not answers:
        return {"ok": None, "differences": [], "error": "the VLM gave no readable answer", "reads": len(calls)}
    if won is None:
        # a split reader is not a verdict either way: reported for a person, never a pass
        return {"ok": None, "differences": [d for a in answers for d in a["differences"]][:6],
                "error": f"the VLM's {len(answers)} reading(s) disagreed with each other", "reads": len(calls)}
    return {"ok": won, "differences": [] if won else group[0]["differences"], "error": None, "reads": len(calls)}


def review_design(workspace: str, rels: List[str], ui: dict, mockup_html: str, covers_of: Dict[str, List[str]],
                  shows_of: Optional[Dict[str, List[str]]] = None, arrangement: bool = False,
                  viewport_of: Optional[Dict[str, tuple]] = None) -> List[dict]:
    """One verdict per proposed baseline against the mockup's state its row covers."""
    out = []
    for rel in rels:
        m = _CASE_RE.search(rel)
        case = m.group(1).upper() if m else None
        ref = state_ref_for_case(ui, covers_of.get(case) or [], (shows_of or {}).get(case) or []) if case else None
        state, nth = ref if ref else (None, 0)
        if not state:
            out.append({"rel": rel, "case": case, "state": None, "ok": None, "differences": [],
                        "error": "no ui state for this row's Covers"})
            continue
        v = design_fidelity(os.path.join(workspace, rel), mockup_html, state, arrangement=arrangement, nth=nth,
                            viewport=(viewport_of or {}).get(case))
        out.append(dict(v, rel=rel, case=case, state=state))
    return out


def design_mismatch_line(key: str, verdicts: List[dict]) -> str:
    """The one machine line the chain reads: `DESIGN MISMATCH: ONODE-50: TC-013 (error:plate_required) — …`."""
    bad = [v for v in verdicts if v.get("ok") is False]
    if not bad:
        return ""
    return "DESIGN MISMATCH: " + "; ".join(
        f"{key}: {v['case']} ({v['state']}) — {' | '.join(v['differences'][:3])}" for v in bad)
