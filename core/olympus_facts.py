"""What Apollo knows about Olympus itself (OLY-68, 1 Jan 2027).

Apollo answered from the KB (cards, code, tests) and six SQL tables. Asked from the home page, a
person's first questions are about Olympus: what waits for me, what is running and why is it stuck,
what does gate 2 check, who is Themis. Two tools, no LLM:

- `olympus_status(project)` — the home page's own data (/home/data on the gateway): headline numbers,
  what waits for a person, cards in flight, the daemon and regression state. One source with the page,
  so Apollo never says something the page contradicts.
- `explain_olympus(topic)` — Olympus's own documentation (CLAUDE.md, every agent's role.md), the
  paragraphs that match the topic, each with its `file:line` so the answer can be followed back.
"""
import json
import os
import re
import urllib.request
from typing import Callable, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY = os.getenv("A2A_GATEWAY_URL") or "http://127.0.0.1:8100"


# ---------------------------------------------------------------- the home page's data

def _fetch(project: str) -> dict:
    url = f"{GATEWAY.rstrip('/')}/home/data" + (f"?project={project}" if project else "")
    with urllib.request.urlopen(url, timeout=20) as r:          # noqa: S310 — our own gateway
        return json.loads(r.read().decode("utf-8"))


def _ago(s) -> str:
    if s is None:
        return "?"
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min"


def olympus_status(project: str = "", fetch: Callable[[str], dict] = None) -> str:
    """The state of Olympus now, as the home page shows it."""
    try:
        d = (fetch or _fetch)((project or "").strip().upper())
    except Exception as e:                                          # noqa: BLE001
        return f"Error: the gateway's /home/data did not answer ({str(e)[:160]}) — is the gateway running?"
    h = d.get("headline") or {}
    lines = [f"🔗 Reference: {GATEWAY}/home (project {d.get('project')}; projects: {', '.join(d.get('projects') or [])})",
             f"Project {d.get('project')}: {h.get('done')} of {h.get('cards')} cards delivered; LLM cost "
             f"${h.get('usd', 0):.2f} in all, ${h.get('per_card', 0):.2f} per card; QA cases of its cards "
             f"{h.get('pass')}/{h.get('cases')} passing ({h.get('fail')} failing)."]
    w = d.get("waiting") or []
    lines.append(f"\nWaiting for a person ({len(w)}):" if w else "\nNothing is waiting for a person.")
    for i in w:
        lines.append(f"- [{i.get('kind')}] {i.get('title')} — {i.get('detail')}"
                     + (f" · open: {i['href']}" if i.get("href") else "")
                     + (f" · command: {i['cmd']}" if i.get("cmd") else ""))
        for ln in (i.get("links") or [])[:8]:
            lines.append(f"    · {ln.get('text')} {ln.get('href')}")
    f = d.get("in_flight") or []
    lines.append(f"\nIn flight ({len(f)}): a card with chain events in the last 7 days, not Done" if f
                 else "\nNo card is in flight.")
    for c in f:
        state = ("BLOCKED: " + "; ".join(b.get("text", str(b)) if isinstance(b, dict) else str(b)
                                          for b in c.get("blocked") or [])) if c.get("blocked") else \
            (f"silent for {_ago(c.get('age_s'))} (no chain event since {c.get('since')})" if c.get("stalled")
             else f"last event {_ago(c.get('age_s'))} ago")
        lines.append(f"- {c.get('key')} {c.get('summary', '')[:90]} — stage {c.get('stage_name')}: "
                     f"{c.get('doing')} (event {c.get('event')}); {state} · trace: {GATEWAY}/trace/{c.get('key')}")
    o = d.get("ops") or {}
    kb, t = o.get("kb_sync") or {}, o.get("tests") or {}
    if kb or t:
        lines.append("\nOperations:")
        if kb:
            lines.append(f"- KB sync: {'running' if kb.get('alive') else 'NOT running'}, steps "
                         f"{'ok' if kb.get('ok') else 'failing'}, drift {'clean' if kb.get('drift_clean') else 'NOT clean'}"
                         + (f", last round {_ago(kb.get('last_round_age_s'))} ago" if kb.get("last_round_age_s") is not None else ""))
        if t:
            lines.append(f"- regression: {t.get('passed')}/{t.get('total')} ({t.get('run_id', '')})")
    if d.get("errors"):
        lines.append("\nWhat the page could not read: " + "; ".join(map(str, d["errors"]))[:400])
    return "\n".join(lines)


# ---------------------------------------------------------------- Olympus's own documentation

# Thai words a person uses for Olympus's parts, and the English the docs use
_ALIASES = {
    "ด่าน": "gate", "ด่าน0": "gate 0", "ด่าน1": "gate 1", "ด่าน2": "gate 2", "ด่าน3": "gate 3",
    "ผู้ตรวจ": "themis", "ออกแบบระบบ": "prometheus", "ออกแบบเทส": "athena", "นักพัฒนา": "hephaestus",
    "รันเทส": "artemis", "คลังความรู้": "apollo", "ดีพลอย": "deploy hermes", "ช่องโหว่": "vulnerability",
    "ค่าใช้จ่าย": "cost rates", "เงินหมด": "quota spent balance paused", "หยุด": "paused stopped", "สัญญา": "contract", "การ์ด": "card",
    "เทสเคส": "test case csv", "ภาพ": "screenshot baseline visual", "ฐานข้อมูล": "database migrations liquibase",
    "แดง": "red failing", "เขียว": "green passing", "รีวิว": "review", "ทีมแดง": "red team ares",
    "ทีมน้ำเงิน": "blue team aegis",
}
_STOP = {"the", "a", "an", "is", "are", "what", "how", "does", "do", "of", "to", "in", "and", "or", "why",
         "คือ", "อะไร", "ยังไง", "ทำไม", "ของ", "ที่", "และ", "ไหม", "มั้ย"}


def _terms(topic: str) -> List[str]:
    t = topic.lower()
    for th, en in _ALIASES.items():
        if th in t.replace(" ", "") or th in t:
            t += " " + en
    t = re.sub(r"gate\s+(\d)", r"gate\1", t)
    words = [w for w in re.findall(r"[a-z0-9_.\-]+|[\u0e00-\u0e7f]+", t) if w not in _STOP and len(w) > 1]
    return list(dict.fromkeys(words))


def _paragraphs(path: str) -> List[Tuple[int, str]]:
    """(first line number, text) per paragraph: a blank line or a new top-level bullet starts one."""
    out, start, buf = [], 0, []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            starts = line.startswith(("- ", "#")) or re.match(r"\s{1,4}\*\*[A-Z]", line)
            if (not line.strip() or starts) and buf:
                out.append((start, "".join(buf)))
                buf = []
            if line.strip():
                if not buf:
                    start = n
                buf.append(line)
    if buf:
        out.append((start, "".join(buf)))
    return out


def _docs() -> List[str]:
    files = [os.path.join(ROOT, "CLAUDE.md")]
    adir = os.path.join(ROOT, "agents")
    for a in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
        p = os.path.join(adir, a, "role.md")
        if os.path.isfile(p):
            files.append(p)
    return files


def explain_olympus(topic: str, top: int = 3, files: Optional[List[str]] = None) -> str:
    """The paragraphs of Olympus's docs that best match `topic`, each with file:line."""
    terms = _terms(topic or "")
    if not terms:
        return "Error: say what to explain (an agent, a gate, a word on the page)."
    scored = []
    for path in files or _docs():
        try:
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
        except ValueError:                       # another drive (Windows)
            rel = path.replace("\\", "/")
        for line, text in _paragraphs(path):
            low = re.sub(r"gate\s+(\d)", r"gate\1", text.lower())
            hits = [w for w in terms if w in low]
            if not hits:
                continue
            # every distinct term counts, a term in the paragraph's opening (its bold title) counts
            # double; among equals the shorter paragraph is the more specific one
            score = 2 * len(hits) + sum(1 for w in hits if w in low[:200]) - len(low) / 20000
            scored.append((score, rel, line, text.strip()))
    if not scored:
        return f"Nothing in Olympus's docs (CLAUDE.md, agents/*/role.md) matches {topic!r}."
    scored.sort(key=lambda s: -s[0])
    out = []
    for score, rel, line, text in scored[:top]:
        out.append(f"🔗 Reference: {rel}:{line}\n{text[:1400]}" + (" …" if len(text) > 1400 else ""))
    return "\n\n".join(out)
