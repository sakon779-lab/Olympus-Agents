"""What a page already shows stays, unless the card says otherwise (completion.keeps_delivered_ui).

DECO-86 (2 Jan 2027): a card about LAYOUT — "the app screens stop being a 390px phone frame",
scope "texts, prices, search, share and heart unchanged" — ended with the live home page missing
its links to /brand and /guide, the "now searching sofa · table" button and the "or try a sample"
line, and carrying three numbered steps nobody asked for. The agent-drawn mockup had invented them
(its impression score was low, so the designer filled the page), the visual review after the
deploy called the real page "does not follow its mockup", the developer rebuilt the page to match,
and gate 3's reviewer approved. Every step was plausible; nothing measured what the page LOST.

This does, with no LLM: for every .html file the branch changes that origin/main also has, the
links (href) and the visible text runs main's version shows and the branch's does not. An item the
card's contract names (anywhere in its text) may go — that is the card asking. Anything else is
refused at the developer's Definition of Done, named, with the way out: put it back, or end the
round BLOCKED so the designer writes the removal into the contract.

Additions are not judged here: a card adds things all the time, and the reviewer reads them.
"""
from __future__ import annotations

import html as _html
import json
import re
from typing import Iterable

_DROP = re.compile(r"<(script|style|template|noscript)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_HREF = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"'#][^"']*)["']""", re.I)
_LETTER = re.compile(r"[A-Za-z\u0E00-\u0E7F]")


def _norm(s: str) -> str:
    return " ".join(_html.unescape(s).split())


def links(page: str) -> set:
    """Every <a href> the page carries (in-page anchors left out)."""
    return {h.strip() for h in _HREF.findall(_DROP.sub(" ", page or "")) if h.strip()}


def texts(page: str) -> set:
    """The visible text runs of the page: what sits between tags, scripts and styles left out.
    A run needs a letter (Thai or Latin) and three characters — an emoji or a digit alone is
    decoration, not content."""
    body = _DROP.sub(" ", page or "")
    out = set()
    for run in _TAG.split(body):
        t = _norm(run)
        if len(t) >= 3 and _LETTER.search(t):
            out.add(t)
    return out


def removed(before: str, after: str) -> dict:
    """{links: [...], texts: [...]} main's page shows and the branch's page does not."""
    return {"links": sorted(links(before) - links(after)),
            "texts": sorted(texts(before) - texts(after))}


def _named(item: str, contract_text: str) -> bool:
    return bool(item) and _norm(item).lower() in contract_text


def gaps(pages: Iterable, contract: dict | None) -> list:
    """[(path, kind, item)] a branch removes that the contract does not name. `pages` yields
    (path, main_text, branch_text); a page new on the branch (main_text None) removes nothing."""
    ctext = _norm(json.dumps(contract or {}, ensure_ascii=False)).lower()
    seen, out = set(), []
    for path, before, after in pages:
        if before is None or after is None:
            continue
        r = removed(before, after)
        for kind in ("links", "texts"):
            for item in r[kind]:
                if (kind, item) in seen or _named(item, ctext):
                    continue
                seen.add((kind, item))          # the same text in a source and its built copy: once
                out.append((path, kind, item))
    return out


def format_gaps(found: list, limit: int = 15) -> str:
    lines = []
    for path, kind, item in found[:limit]:
        what = "link →" if kind == "links" else "text"
        lines.append(f"- {path}: {what} {item[:140]}")
    more = f"\n… and {len(found) - limit} more" if len(found) > limit else ""
    return "\n".join(lines) + more
