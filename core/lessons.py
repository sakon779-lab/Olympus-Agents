# -*- coding: utf-8 -*-
"""What this project's earlier rounds were refused for, told to the next round up front (OLY-47, 14 Nov 2026).

Prior art: experiential memory for agents. Reflexion (2023) kept a verbal lesson per failed
attempt; IBM's trajectory-informed memory (arXiv 2603.10600) mines execution traces for the
decisions that led to failures and recoveries; Experiential Reflective Learning (arXiv 2603.24639)
keeps a pool of heuristics and injects the relevant few; pi-self-learning ranks learnings by
frequency and recency. Their shared weakness, which the papers name: lessons an LLM writes about
itself drift, duplicate, and re-explain the same failure.

Olympus already has the ground truth those systems approximate: every refusal is a guardrail's
own words, emitted by code at the moment the agent got it wrong. ONODE-42's Athena was refused 8
times by the same Covers rule in one round; ONODE-29 ran sixteen rounds, many tripping gates the
round before had already tripped. Each round started blank.

So, with no LLM:
  * record()  — run_tool writes every refusal (a hook's Block, or a tool answer that opens with
    ❌/⛔/🚫) to logs/lessons/refusals.jsonl: agent, project, card, action, guardrail id when known,
    a normalized SIGNATURE (digits, quoted text, ids and paths folded) and the message head.
  * brief()   — at prompt time, the signatures that refused THIS agent on THIS project on at least
    two different cards (a lesson that generalises, not one card's typo), ranked by distinct cards
    and recency (half-life 14 days), top LESSONS_TOP (5), each with its latest message verbatim:
    the rule's own words, never a paraphrase.
  * backfill() — the same records mined from logs/history/*.jsonl (every LLM call, in full), so the
    first round after this ships already knows what the last month cost.

It is advice in the prompt (like team steering); the guardrails still refuse. LESSONS=0 turns it off.

The other half of the memory, what the FINISHED rounds did (files read, commands that worked, how
many tries each rule here took to get past), is core/worked.py; a rule's line in the brief carries
its recovery figure from there.
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
import time
from collections import defaultdict
from typing import Optional

_REFUSAL = re.compile(r"^\s*(❌|⛔|🚫|🛑|\[ERROR\]|\[REJECTED\])")
_READS = {"read_file", "list_files", "get_jira_issue", "ask_apollo", "read_source", "read_source_file",
          "get_design_contract", "get_design_system", "read_card_mockups", "search_robot_syntax",
          "search_code", "query_db", "git_status", "git_diff"}
_KEY = re.compile(r"\b([A-Z][A-Z0-9]+)-\d+\b")
_GID = re.compile(r"\[((?:tool|artifact|contract|completion|review|revision|loop|runtime|security|deploy)\.[a-z_]+)\]")
HALF_LIFE_DAYS = 14.0
JIT_MARK = "💡 How earlier "     # core/worked.jit_note's opening: what a refusal carries is not its rule


def _dir() -> str:
    d = os.getenv("LESSONS_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "lessons")
    os.makedirs(d, exist_ok=True)
    return d


def _path() -> str:
    return os.path.join(_dir(), "refusals.jsonl")


def enabled() -> bool:
    return (os.getenv("LESSONS") or "1").strip().lower() not in ("0", "false", "off", "no")


def who(agent) -> str:
    """One spelling per agent. Every loop names itself in lower case (run_loop(agent="athena"): the
    checkpoint file's name) while the history recorder and the backfill write "Athena" — so from
    14 Nov, when this shipped, to 15 Nov the live brief asked for "athena", matched none of the
    1,284 backfilled rows and reached no round at all. The eval used one spelling on both sides."""
    return str(agent or "").strip().capitalize()


def recordable(agent) -> bool:
    """A live round's facts are kept only when its conversation is: the history recorder has
    written this agent's LLM calls in this process (so every row can be traced to its turn), or
    LESSONS_DIR names a store of the caller's own. An eval that drives a real loop with a scripted
    model on a real card key would otherwise write its fiction into the project's record."""
    if os.getenv("LESSONS_DIR"):
        return True
    try:
        from core import history_recorder
        return history_recorder.recording(agent)
    except Exception:  # noqa: BLE001
        return False


def signature(message: str) -> str:
    """The refusal's first meaningful line with the case-specific parts folded, so the same rule
    refusing two cards reads as one lesson."""
    lines = [ln.strip() for ln in str(message or "").splitlines() if ln.strip()]
    head = ""
    for ln in lines[:4]:
        t = re.sub(r"^[\W_]*(?:(?:ERROR|REJECTED|BLOCKED|SYSTEM ERROR)\b\]?)?[\W_]*", "", ln)
        if len(t) >= 12:
            head = t
            break
    head = head or (lines[0] if lines else "")
    # an apostrophe inside a word is not a quotation mark: "the developer's unit layer … this
    # contract's are: E1" folded everything between the two as one quoted string, so from 9 Nov
    # the Covers rule was logged under a second signature and its history split in two (found
    # 16 Nov, on the first live refusal after the lessons reached real rounds)
    s = re.sub(r"`[^`]*`|\"[^\"]*\"|(?<![A-Za-z0-9])'[^']*'(?![A-Za-z0-9])|“[^”]*”", "…", head)
    s = re.sub(r"\[[^\]]*\]", "[…]", s)
    s = re.sub(r"\{[^}]*\}", "{…}", s)
    s = _KEY.sub(r"\1-#", s)
    s = re.sub(r"\b(TC|W|E|X|B)-?\d+\b", r"\1#", s)
    s = re.sub(r"(?:[\w.-]+[/\\])+[\w.-]+", "<path>", s)
    s = re.sub(r"\d+", "#", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:140]


def _project(key: str) -> str:
    m = _KEY.match(str(key or ""))
    return m.group(1) if m else ""


_CONTAINER = re.compile(r"error\(s\)|problem\(s\)|gap\(s\)|Fix ALL|Fix EVERY", re.I)
_BULLET = re.compile(r"^\s*[-•*]\s+(\S.*)$")
_NAVIGATION = re.compile(r"not found|is not in|does not exist|no such file|cannot find", re.I)


def items(message: str) -> list:
    """[(signature, the rule's own words)] — a refusal that lists several problems is several
    lessons: "CSV Validation Failed (3 errors)" says nothing; each bullet under it is a rule."""
    msg = str(message or "").split(JIT_MARK)[0]     # a recall riding the refusal is not the rule
    lines = msg.splitlines()
    header = next((ln.strip() for ln in lines if ln.strip()), "")
    if _CONTAINER.search(header):
        out, section = [], ""
        for ln in lines[1:]:
            s = ln.strip()
            if s.startswith("──"):
                section = s.strip("─ ").strip()
                continue
            b = _BULLET.match(ln)
            if b:
                sig = (section + ": " if section else "") + signature(b.group(1))
                out.append((sig[:160], (header + ("\n── " + section + " ──" if section else "") +
                                        "\n- " + b.group(1))[:700]))
        if out:
            return out[:10]
    return [(signature(msg), msg[:700])]


def rows(agent: str, action: str, message: str, key: str, ts: float, gid: str = "", **extra) -> list:
    """The log rows one refusal becomes ([] when it is not one)."""
    msg = str(message or "")
    if not gid and not _REFUSAL.match(msg):
        return []
    if action in _READS and not gid and _NAVIGATION.search(msg):
        return []                # "file not found" is navigation, not a lesson
    if not gid:
        m = _GID.search(msg)
        gid = m.group(1) if m else ""
    return [dict({"ts": ts, "agent": who(agent), "project": _project(key), "card": key or "", "action": action,
                  "gid": gid, "sig": sig, "msg": text}, **extra) for sig, text in items(msg)]


def record(agent: str, action: str, message: str, gid: Optional[str] = None, key: Optional[str] = None,
           ts: Optional[float] = None, path: Optional[str] = None) -> int:
    """Write one refusal (as many rows as it names rules). 0 when it is not one."""
    if key is None:
        try:
            from core.agent_context import get_issue_key
            key = get_issue_key() or ""
        except Exception:  # noqa: BLE001
            key = ""
    rs = rows(agent, action, message, key, ts or time.time(), gid or "")
    if not rs:
        return 0
    try:
        with open(path or _path(), "a", encoding="utf-8") as f:
            for r in rs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return len(rs)
    except OSError:
        return 0


def _load(path: Optional[str] = None) -> list:
    out = []
    try:
        with open(path or _path(), encoding="utf-8") as f:
            for ln in f:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def lessons(agent: str, project: str, days: int = 45, top: int = None, min_cards: int = 2,
            now: Optional[float] = None, path: Optional[str] = None) -> list:
    """[{sig, gid, action, count, cards, last, msg, score}] ranked, for one agent on one project."""
    top = int(top if top is not None else os.getenv("LESSONS_TOP") or 5)
    now = now or time.time()
    since = now - days * 86400
    groups = defaultdict(list)
    agent = who(agent)
    for r in _load(path):
        if who(r.get("agent")) != agent or r.get("project") != project or float(r.get("ts") or 0) < since:
            continue
        groups[(r.get("action"), r.get("gid") or "", r.get("sig"))].append(r)
    out = []
    try:        # a rule the registry no longer has cannot refuse anyone: its lesson has expired
        from core.guardrails import REGISTRY as _reg
    except Exception:  # noqa: BLE001
        _reg = None
    for (action, gid, sig), rs in groups.items():
        if gid and _reg is not None and gid not in _reg:
            continue
        cards = list(dict.fromkeys(r.get("card") for r in sorted(rs, key=lambda r: float(r.get("ts") or 0)) if r.get("card")))
        if len(cards) < min_cards:
            continue
        last = max(rs, key=lambda r: float(r.get("ts") or 0))
        age = (now - float(last.get("ts") or now)) / 86400
        score = (2 * len(cards) + 0.5 * len(rs)) * math.pow(0.5, age / HALF_LIFE_DAYS)
        out.append({"sig": sig, "gid": gid, "action": action, "count": len(rs), "cards": cards,
                    "last": float(last.get("ts") or 0), "msg": last.get("msg", ""), "score": score})
    out.sort(key=lambda x: -x["score"])
    return out[:top]


def brief(agent: str, key: Optional[str] = None, **kw) -> str:
    """The prompt section ("" when there is nothing to say or LESSONS=0)."""
    if not enabled():
        return ""
    if key is None:
        try:
            from core.agent_context import get_issue_key
            key = get_issue_key() or ""
        except Exception:  # noqa: BLE001
            key = ""
    project = _project(key)
    if not project:
        return ""
    agent = who(agent)
    ls = lessons(agent, project, **kw)
    if not ls:
        return ""
    parts = [f"## What earlier {project} rounds were refused for — get these right the first time",
             f"Olympus's own refusal log: each rule below refused {agent} on at least two different {project} "
             f"cards. The text is the rule's own words from its latest refusal. The rules still apply; "
             f"this is so you do not spend a turn finding them again."]
    try:        # how hard each rule was to get past, from the record of what worked (core/worked)
        from core import worked
        got_past = worked.recovery(agent, project, **{k: v for k, v in kw.items() if k in ("days", "now")})
    except Exception:  # noqa: BLE001
        worked, got_past = None, {}
    for i, l in enumerate(ls, 1):
        when = time.strftime("%d %b", time.localtime(l["last"]))
        cards = ", ".join(l["cards"][-4:]) + (" …" if len(l["cards"]) > 4 else "")
        rule = f"[{l['gid']}] " if l["gid"] else ""
        excerpt = re.sub(r"\n{2,}", "\n", l["msg"].strip())[:420]
        note = worked.recovery_note(got_past.get((l["action"], l["sig"]))) if worked else ""
        parts.append(f"{i}. {rule}{l['action']} — {l['count']}× on {cards} (last {when}"
                     f"{'; ' + note if note else ''}):\n{excerpt}")
    return "\n\n".join(parts)


# ── reading refusals out of a conversation (the live hook and the backfill share this) ─────────

# how a tool's answer reaches the model: "Tool Output (save_test_design): …" or "Tool Output: …"
_FRAME = re.compile(r"^\s*Tool Output(?:\s*\((?P<act>[a-z_]+)\))?\s*:\s*", re.I)
_NOT_LESSONS = {"run_command", "run_sandbox_command", "run_project_checks", "run_k6", "run_tests"}


def _action_of(text: str) -> str:
    m = re.search(r'"action"\s*:\s*"([a-z_]+)"', str(text or ""))
    return m.group(1) if m else ""


def refusals_in(msgs: list, start: int = 0):
    """(action, refusal text) for every assistant action answered by a refusal, from msgs[start:]
    on (the assistant message just before `start` counts — it asked for what was refused). A
    failing test or command is a red run, not a rule: those actions never yield a lesson."""
    for i in range(max(1, start), len(msgs)):
        a, u = msgs[i - 1], msgs[i]
        if a.get("role") != "assistant" or u.get("role") != "user":
            continue
        body = str(u.get("content") or "")
        m = _FRAME.match(body)
        act = (m.group("act") if m and m.group("act") else "") or _action_of(a.get("content"))
        body = body[m.end():] if m else body
        if not act or not _REFUSAL.match(body) or act in _NOT_LESSONS:
            continue
        yield act, body


def observe(agent: str, before: list, after: list, key: Optional[str] = None) -> int:
    """Record the refusals a turn added (messages of `after` beyond `before`). A history compacted
    during the turn is shorter than before: then only its last four messages are read."""
    if not recordable(agent):
        return 0
    start = len(before) if len(after) >= len(before) else max(0, len(after) - 4)
    if not key:
        try:
            from core.agent_context import get_issue_key
            key = get_issue_key() or ""
        except Exception:  # noqa: BLE001
            key = ""
    if not key:     # an untagged run: the card its own task names
        first = next((str(m.get("content") or "") for m in after if m.get("role") == "user"), "")
        km = _KEY.search(first)
        key = km.group(0) if km else ""
    n = 0
    for act, body in refusals_in(after, start):
        n += record(agent, act, body, key=key)
    return n


def backfill(history_dir: str, out_path: Optional[str] = None, agents=None) -> dict:
    """Mine every recorded conversation (logs/history/*.jsonl, core/history_recorder) the same way.
    Idempotent per run file: a file already mined (its name is in the log as `src`) is skipped."""
    from core.history_recorder import load
    out_path = out_path or _path()
    done = {r.get("src") for r in _load(out_path) if r.get("src")}
    stats = {"files": 0, "skipped": 0, "refusals": 0}
    for p in sorted(glob.glob(os.path.join(history_dir, "*.jsonl"))):
        name = os.path.basename(p)
        if name in done:
            stats["skipped"] += 1
            continue
        try:
            meta, calls = load(p)
        except Exception:  # noqa: BLE001
            continue
        agent = meta.get("agent") or name.split("_")[0]
        if agents and agent not in agents:
            continue
        try:
            ts = time.mktime(time.strptime(str(meta.get("started", ""))[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            ts = os.path.getmtime(p)
        stats["files"] += 1
        key, seen, recs = "", set(), []
        for c in calls:
            msgs = c.get("messages") or []
            if not key:
                first = next((str(m.get("content") or "") for m in msgs if m.get("role") == "user"), "")
                km = _KEY.search(first)
                key = km.group(0) if km else ""
            for act, body in refusals_in(msgs):
                h = (act, body[:300])
                if h in seen:
                    continue
                seen.add(h)
                recs.extend(rows(agent, act, body, key, ts, src=name))
        with open(out_path, "a", encoding="utf-8") as f:
            for r in recs or [{"ts": ts, "agent": agent, "src": name, "empty": True}]:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        stats["refusals"] += len(recs)
    return stats


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Olympus's refusal log: backfill it, or show an agent's brief")
    ap.add_argument("--backfill", action="store_true", help="mine logs/history into the log (idempotent)")
    ap.add_argument("--agent", help="show the brief this agent would get")
    ap.add_argument("--card", help="…on this card's project (e.g. ONODE-60)")
    a = ap.parse_args(argv)
    if a.backfill:
        hist = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "history")
        print(backfill(hist))
    if a.agent:
        print(brief(a.agent, a.card or "") or f"(nothing yet for {a.agent} on {a.card})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
