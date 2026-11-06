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
visible only if those exact words appear on the screen, in any size or colour).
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


def review_shot(png_path: str, shows: List[str], hides: List[str]) -> dict:
    """{"ok": True|False|None, "missing": [shows not seen], "forbidden": [hides seen],
    "error": str|None, "raw": str}. ok=None = unreviewed (no expectations, or the VLM could not
    answer) — never a pass."""
    texts = list(dict.fromkeys([t for t in list(shows or []) + list(hides or []) if t]))
    if not texts:
        return {"ok": None, "missing": [], "forbidden": [], "error": "no screen expectations", "raw": ""}
    try:
        with open(png_path, "rb") as f:
            data = f.read()
    except OSError as e:
        return {"ok": None, "missing": [], "forbidden": [], "error": f"cannot read {png_path}: {e}", "raw": ""}
    from core.vlm_client import describe_image
    raw = describe_image(data, PROMPT % json.dumps(texts, ensure_ascii=False)) or ""
    parsed = _parse(raw)
    if parsed is None:
        logger.warning(f"visual review: the VLM gave no readable answer for {os.path.basename(png_path)}")
        return {"ok": None, "missing": [], "forbidden": [], "error": "the VLM gave no readable answer", "raw": raw[:300]}
    visible = set(parsed["visible"])
    missing = [t for t in shows or [] if t not in visible]
    forbidden = [t for t in hides or [] if t in visible]
    return {"ok": not missing and not forbidden, "missing": missing, "forbidden": forbidden, "error": None, "raw": raw[:300]}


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
