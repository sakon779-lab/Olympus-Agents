# -*- coding: utf-8 -*-
"""What this project's FINISHED rounds did, told to the next round up front (OLY-47, 15 Nov 2026).

core/lessons tells a fresh round what earlier rounds were REFUSED for. That is the failure half of
experiential memory. IBM's trajectory-informed memory (arXiv 2603.10600) names three kinds of tip
and only one of them comes from failures: a strategy tip from a clean success, a recovery tip from
a failure the agent got past, an optimization tip from a success that wasted steps. Their tips are
written by an LLM reading the trajectory, and the paper names the cost: tips drift and restate.

Olympus records every turn already, so the same three are read off the record with no LLM:

  * strategy     — the files the finished rounds of this agent on this project read, and the
                   commands that exited 0 for them, each counted by how many CARDS needed it.
                   Measured on ONODE before this existed: 23 cards' Hephaestus rounds each spent a
                   turn reading .olympus/gates.json to learn the same four commands.
  * optimization — the commands that failed on two or more cards and never once exited 0.
                   ONODE: `python -m pytest -q` on four cards of a Node repo (the chain's own task
                   text said "run pytest"; fixed the same day because this list showed it).
  * recovery     — for every rule that refused an action: how many tries the round needed before
                   the same action was accepted, or that the round ended still refused. It rides
                   the rule's line in the lessons brief, and `--costly` ranks the rules by tries
                   lost for people: a rule that takes four tries to satisfy has a message that
                   does not teach (ONODE-42's Covers hint refused Athena eight times in one round).

A fact here is what a tool answered, never what the model said about it. "Finished" is the loop's
own verdict (Done with a result that is not a failure); a piped command proves nothing about its
first program (the exit code is the last one's), so it is not counted either way. It is advice in
the first user message, next to the lessons; `LESSONS_WORKED=0` (or `LESSONS=0`) turns it off.
"""
from __future__ import annotations

import glob
import json
import os
import re
import statistics
import subprocess
import time
from collections import defaultdict
from typing import Callable, Optional

from core import lessons as L

_READ_ACTIONS = {"read_file", "read_source", "read_source_file"}
_RUN_ACTIONS = {"run_command", "run_sandbox_command"}
_OK = re.compile(r"^\s*(✅|\[SUCCESS\])")
_FAILED = re.compile(r"^\s*(❌|\[ERROR\])\s*Command Failed")
_BAD_END = re.compile(r"^\s*(❌|⛔|🚫|🛑|\[ERROR\])|BLOCKED|NOTHING TO DELIVER")
# shell plumbing: it works everywhere and tells the next round nothing about THIS repo
_PLUMBING = {"git", "grep", "findstr", "dir", "ls", "cat", "type", "cd", "echo", "head", "tail", "sed",
             "find", "where", "which", "pwd", "more", "wc", "del", "rm", "mkdir", "copy", "move", "cp",
             "mv", "rg", "tree", "set", "if", "for", "start", "timeout", "sleep", "awk", "sort", "touch"}
_FILE = re.compile(r"(?<![\w/\\.@-])(?:[\w.@-]+[/\\])*[\w.@-]+\.(?:tsx?|jsx?|mjs|cjs|py|robot|ya?ml|json|csv|"
                   r"sql|md|html|css|sh|txt|xml|toml|gd)\b")
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
MIN_CARDS = 3


def _path() -> str:
    return os.path.join(L._dir(), "worked.jsonl")


def enabled() -> bool:
    return L.enabled() and (os.getenv("LESSONS_WORKED") or "1").strip().lower() not in ("0", "false", "off", "no")


def norm_path(p) -> str:
    """A repo-relative path with forward slashes ("" for a path outside any repo: it says nothing
    about the project). An absolute path inside an agent's clone (<Repo>_<Agent>/…) loses the clone."""
    s = str(p or "").strip().strip("\"'").replace("\\", "/")
    s = re.sub(r"^.*?/[\w.-]+_[A-Z][a-z]+/", "", s)
    s = re.sub(r"^(?:\./)+", "", s)
    return "" if (not s or re.match(r"^(?:[A-Za-z]:)?/", s) or s.startswith("..")) else s[:200]


def shape(cmd) -> str:
    """The command with its file arguments folded ("npx vitest run <file>"), so the same way of
    running one test file on two cards is one fact. "" for a piped command: the exit code a pipe
    returns is its LAST program's, so it proves nothing about the first."""
    s = re.sub(r"\s+", " ", str(cmd or "").strip())
    if not s or _PIPE.search(_QUOTED.sub("", s)):
        return ""
    s = re.sub(r"\s*[12]?>&?\s*\S+\s*$", "", s)
    return _FILE.sub("<file>", s)[:160]


def worth_telling(sh: str) -> bool:
    """False when every program in the command is shell plumbing (git status, findstr, dir)."""
    progs = [seg.strip().split(" ")[0].lower() for seg in re.split(r"&&|;", sh) if seg.strip()]
    return any(p and p not in _PLUMBING for p in progs)


def _parse(text) -> tuple:
    """(action, args) of an assistant reply — the loop's own parser first, a pattern as the fallback."""
    text = str(text or "")
    try:
        from core.parser import extract_all_jsons
        for j in extract_all_jsons(text) or []:
            if isinstance(j, dict) and j.get("action"):
                args = j.get("args") if isinstance(j.get("args"), dict) else {}
                if isinstance(args.get("args"), dict):      # a model that nested its args once more
                    args = dict(args["args"], **{k: v for k, v in args.items() if k != "args"})
                return str(j["action"]), args
    except Exception:  # noqa: BLE001
        pass
    return L._action_of(text), {}


def exchanges(msgs: list, start: int = 0):
    """(action, args, the tool's answer) for every assistant action a tool answered, msgs[start:] on."""
    for i in range(max(1, start), len(msgs)):
        a, u = msgs[i - 1], msgs[i]
        if a.get("role") != "assistant" or u.get("role") != "user":
            continue
        body = str(u.get("content") or "")
        m = L._FRAME.match(body)
        if not m:
            continue
        action, args = _parse(a.get("content"))
        if action:
            yield action, args, body[m.end():]


def digest(triples, streaks: dict) -> list:
    """The facts a run of exchanges holds, as partial rows. `streaks` ({action: [[sig, …], …]})
    carries the refusals still waiting for the same action to be accepted; it is updated in place."""
    out = []
    for action, args, body in triples:
        refused = bool(L._REFUSAL.match(body))
        if action in _READ_ACTIONS and not refused:
            p = norm_path(args.get("file_path") or args.get("path") or args.get("filename"))
            if p:
                out.append({"k": "read", "what": p})
        elif action in _RUN_ACTIONS:
            sh = shape(args.get("command"))
            if sh and _OK.match(body):
                out.append({"k": "cmd", "what": sh, "ok": True})
            elif sh and _FAILED.match(body):
                out.append({"k": "cmd", "what": sh, "ok": False})
        if action in L._NOT_LESSONS:
            continue                      # a red run is the work, not a rule to get past
        if refused:
            if not (action in L._READS and L._NAVIGATION.search(body)):
                streaks.setdefault(action, []).append([s for s, _ in L.items(body)])
        elif action in streaks:
            out.extend(_settle(action, streaks.pop(action), True))
    return out


def _settle(action: str, tries: list, passed: bool) -> list:
    """One row per rule that stood in the way: the number of refusals that named it."""
    count = defaultdict(int)
    for sigs in tries:
        for s in dict.fromkeys(sigs):
            count[s] += 1
    return [{"k": "pass" if passed else "stuck", "action": action, "sig": s, "tries": n}
            for s, n in count.items()]


def close(streaks: dict, ok: bool) -> list:
    """The round is over: a task_complete that was refused and then ended the round well was
    passed; every other refusal still waiting was never got past."""
    out = []
    for action, tries in list(streaks.items()):
        out.extend(_settle(action, tries, bool(ok and action == "task_complete")))
    streaks.clear()
    return out


def _write(rows: list, path: Optional[str] = None) -> int:
    if not rows:
        return 0
    try:
        with open(path or _path(), "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return len(rows)
    except OSError:
        return 0


def _first_key(msgs: list) -> str:
    first = next((str(m.get("content") or "") for m in msgs if m.get("role") == "user"), "")
    km = L._KEY.search(first)
    return km.group(0) if km else ""


def _key_of(msgs: list, key: Optional[str] = None) -> str:
    """The card: given, else the run's tag, else the one its own task names."""
    if not key:
        try:
            from core.agent_context import get_issue_key
            key = get_issue_key() or ""
        except Exception:  # noqa: BLE001
            key = ""
    return key or _first_key(msgs)


def _stamp(rows: list, agent: str, key: str, run: str, ts: float, **extra) -> list:
    base = {"ts": ts, "agent": L.who(agent), "project": L._project(key), "card": key, "run": run}
    return [dict(base, **r, **extra) for r in rows]


# ── the live hooks (core/loop_graph) ────────────────────────────────────────────────────────────

_STREAKS: dict = {}       # (agent, run) -> streaks; in this process only — a resumed job starts empty


def observe(agent: str, run: str, before: list, after: list, key: Optional[str] = None) -> int:
    """Record what the turn added. A history compacted during the turn is shorter than before:
    then only its last exchange is read."""
    if not L.recordable(agent):
        return 0
    start = len(before) if len(after) >= len(before) else max(0, len(after) - 1)
    rows = digest(exchanges(after, start), _STREAKS.setdefault((agent, run), {}))
    return _write(_stamp(rows, agent, _key_of(after, key), run, time.time()))


def good_end(final: dict) -> bool:
    """The loop's own verdict: the round is done and its result is not a failure."""
    return bool(final.get("done")) and not _BAD_END.search(str(final.get("result") or "")[:240])


def round_end(agent: str, run: str, final: dict, key: Optional[str] = None) -> int:
    """The round reached its verdict: one `round` row, and the refusals still waiting are settled."""
    if not final.get("done") or not L.recordable(agent):
        return 0                  # halted or out of steps: it may resume, and is not finished
    ok = good_end(final)
    rows = close(_STREAKS.pop((agent, run), {}), ok)
    rows.append({"k": "round", "ok": ok, "steps": int(final.get("step") or 0),
                 "result": str(final.get("result") or "")[:160]})
    return _write(_stamp(rows, agent, _key_of(final.get("history") or [], key), run, time.time()))


# ── reading the record ──────────────────────────────────────────────────────────────────────────

def _rows(agent: str, project: str, days: int, now: float, path: Optional[str]) -> list:
    since, agent = now - days * 86400, L.who(agent)
    return [r for r in L._load(path or _path())
            if L.who(r.get("agent")) == agent and r.get("project") == project
            and float(r.get("ts") or 0) >= since]


def on_main(agent: str, key: str) -> Optional[Callable]:
    """path -> is it still on the project's main, from the agent's own clone. None when no clone
    answers (then nothing is filtered)."""
    try:
        from core.config import settings
        ws = settings.workspace_for(L.who(agent), key)
        if not os.path.isdir(os.path.join(ws, ".git")):
            return None
        r = subprocess.run(["git", "-C", ws, "-c", "core.quotepath=off", "ls-tree", "-r", "--name-only",
                            "origin/main"], capture_output=True, text=True, timeout=20,
                           encoding="utf-8", errors="replace")
        names = set(r.stdout.splitlines())
        return (lambda p: p in names) if r.returncode == 0 and names else None
    except Exception:  # noqa: BLE001
        return None


def summary(agent: str, project: str, days: int = 45, now: Optional[float] = None, path: Optional[str] = None,
            exists: Optional[Callable] = None, min_cards: int = MIN_CARDS) -> dict:
    """{rounds, cards, median, last, files:[(path, n)], commands:[(shape, n)], never:[(shape, n)]}
    — {} until finished rounds on `min_cards` different cards are on record."""
    now = now or time.time()
    rs = _rows(agent, project, days, now, path)
    last_round = {}
    for r in rs:
        if r.get("k") == "round":
            last_round[r.get("run")] = r            # a continued job: its latest verdict stands
    good = {run: r for run, r in last_round.items() if r.get("ok")}
    cards = {r.get("card") for r in good.values() if r.get("card")}
    if len(cards) < min_cards:
        return {}
    reads, ran, failed, ever_ok = defaultdict(set), defaultdict(set), defaultdict(set), set()
    own = re.compile(rf"(?i)(?<![A-Za-z0-9]){re.escape(project)}-\d+")
    for r in rs:
        k, what, card = r.get("k"), r.get("what"), r.get("card")
        if k == "read" and r.get("run") in good:
            # a file named after a card (its spec, its CSV, its contract) is one fact about the
            # layout, "tests/<KEY>.spec.ts", not twenty facts about twenty cards
            reads[own.sub("<KEY>", str(what))].add(card)
        elif k == "cmd" and r.get("ok"):
            ever_ok.add(what)
            if r.get("run") in good and worth_telling(what):
                ran[what].add(card)
        elif k == "cmd":
            failed[what].add(card)

    def top(d, n, floor):
        return [(w, len(c)) for w, c in sorted(d.items(), key=lambda x: (-len(x[1]), x[0])) if len(c) >= floor][:n]

    files = top(reads, 24, min_cards)
    if exists is not None and any(exists(p) for p, _ in files):   # none found = not that repo: keep all
        files = [(p, n) for p, n in files if "<KEY>" in p or exists(p)]
    steps = sorted(int(r.get("steps") or 0) for r in good.values() if int(r.get("steps") or 0) > 0)
    return {"rounds": len(good), "cards": len(cards), "last": max(float(r.get("ts") or 0) for r in good.values()),
            "median": int(statistics.median(steps)) if steps else 0,
            "files": files[:int(os.getenv("WORKED_FILES") or 8)],
            "commands": top(ran, int(os.getenv("WORKED_COMMANDS") or 6), min_cards),
            "never": top({w: c for w, c in failed.items() if w not in ever_ok}, 3, 2)}


def brief(agent: str, key: Optional[str] = None, **kw) -> str:
    """The section for a fresh round's first message ("" when there is nothing on record)."""
    if not enabled():
        return ""
    key = key if key is not None else _key_of([])
    project, agent = L._project(key), L.who(agent)
    if not project:
        return ""
    if "exists" not in kw and "path" not in kw:
        kw["exists"] = on_main(agent, key)
    s = summary(agent, project, **kw)
    if not s or not (s["files"] or s["commands"] or s["never"]):
        return ""
    when = time.strftime("%d %b", time.localtime(s["last"]))
    size = f" The middle one took {s['median']} calls." if s["median"] else ""
    parts = [f"## What {project}'s finished rounds did — Olympus's own record, not rules",
             f"{s['rounds']} {agent} round(s) on {s['cards']} {project} cards finished (latest {when}).{size} "
             f"Below is what a tool answered in those rounds, counted by how many cards needed it. It is a "
             f"map so you do not spend turns finding it again; the card and its contract decide what THIS "
             f"round reads and runs."]
    if s["files"]:
        parts.append("Files they read (cards): " + " · ".join(f"{p} ({n})" for p, n in s["files"]))
    if s["commands"]:
        parts.append("Commands that exited 0 (cards): " + " · ".join(f"`{c}` ({n})" for c, n in s["commands"]))
    if s["never"]:
        parts.append("Never exited 0 in any round here (cards that tried): "
                     + " · ".join(f"`{c}` ({n})" for c, n in s["never"]))
    return "\n".join(parts)[:int(os.getenv("WORKED_MAX_CHARS") or 1800)]


def recovery(agent: str, project: str, days: int = 45, now: Optional[float] = None,
             path: Optional[str] = None) -> dict:
    """{(action, sig): {"tries": [n, …] of the rounds that got past it, "stuck": rounds that never did}}"""
    out = defaultdict(lambda: {"tries": [], "stuck": 0})
    for r in _rows(agent, project, days, now or time.time(), path):
        if r.get("k") == "pass":
            out[(r.get("action"), r.get("sig"))]["tries"].append(int(r.get("tries") or 1))
        elif r.get("k") == "stuck":
            out[(r.get("action"), r.get("sig"))]["stuck"] += 1
    return dict(out)


def recovery_note(rec: Optional[dict]) -> str:
    """One clause for a lesson's line ("" without data)."""
    if not rec or not (rec["tries"] or rec["stuck"]):
        return ""
    if rec["tries"]:
        mid = int(statistics.median(rec["tries"]))
        got = f"the rounds that got past it needed {mid} {'try' if mid == 1 else 'tries'} (median of {len(rec['tries'])})"
    else:
        got = "no round on record got past it by retrying"
    return got + (f"; {rec['stuck']} ended still refused" if rec["stuck"] else "")


def costly(project: str, agent: Optional[str] = None, days: int = 45, now: Optional[float] = None,
           path: Optional[str] = None) -> list:
    """For people: the rules ranked by the tries they cost — [{agent, action, sig, lost, passed,
    stuck, median, last}]. `last` is when the rule last stood in a round's way: a rule that was
    fixed keeps its old cost in the window (the first ranking's top two had both been repaired days
    before — one by a detector fix, one by a new message), so read the date before the number, or
    narrow `days` to after the fix."""
    now = now or time.time()
    agg = defaultdict(lambda: {"tries": [], "stuck": 0, "stuck_tries": 0, "last": 0.0})
    for r in L._load(path or _path()):
        if r.get("project") != project or float(r.get("ts") or 0) < now - days * 86400:
            continue
        if agent and L.who(r.get("agent")) != L.who(agent):
            continue
        a = agg[(L.who(r.get("agent")), r.get("action"), r.get("sig"))]
        if r.get("k") in ("pass", "stuck"):
            a["last"] = max(a["last"], float(r.get("ts") or 0))
        if r.get("k") == "pass":
            a["tries"].append(int(r.get("tries") or 1))
        elif r.get("k") == "stuck":
            a["stuck"] += 1
            a["stuck_tries"] += int(r.get("tries") or 1)
    out = [{"agent": k[0], "action": k[1], "sig": k[2], "lost": sum(v["tries"]) + v["stuck_tries"],
            "passed": len(v["tries"]), "stuck": v["stuck"], "last": v["last"],
            "median": int(statistics.median(v["tries"])) if v["tries"] else 0}
           for k, v in agg.items() if k[2] and (v["tries"] or v["stuck"])]
    return sorted(out, key=lambda x: (-x["lost"], -x["stuck"]))


# ── backfill from the recorded LLM calls ────────────────────────────────────────────────────────

def backfill(history_dir: str, out_path: Optional[str] = None, agents=None) -> dict:
    """Mine logs/history/*.jsonl the same way. Each call's reply is paired with the tool answer the
    NEXT call opens on, so a history compacted mid-round loses nothing. A round counts as finished
    when its last reply is task_complete (the recorder holds no verdict). The card is the one the
    file's own task names, never the live run's tag. Idempotent per file."""
    from core.history_recorder import load
    out_path = out_path or _path()
    done = {r.get("src") for r in L._load(out_path) if r.get("src")}
    stats = {"files": 0, "skipped": 0, "rows": 0, "finished": 0}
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
        if (agents and agent not in agents) or not calls:
            continue
        try:
            ts = time.mktime(time.strptime(str(meta.get("started", ""))[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            ts = os.path.getmtime(p)
        key = next((k for k in (_first_key(c.get("messages") or []) for c in calls[:2]) if k), "")
        pairs = []
        for a, b in zip(calls, calls[1:]):
            tail = (b.get("messages") or [{}])[-1]
            if tail.get("role") == "user":
                pairs.append({"role": "assistant", "content": a.get("response") or ""})
                pairs.append(tail)
        streaks: dict = {}
        rows = digest(exchanges(pairs), streaks)
        ok = L._action_of(calls[-1].get("response")) == "task_complete"
        rows += close(streaks, ok)
        rows.append({"k": "round", "ok": ok, "steps": len(calls)})
        stats["files"] += 1
        stats["finished"] += int(ok)
        stats["rows"] += _write(_stamp(rows, agent, key, name, ts, src=name), out_path)
    return stats


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="What finished rounds did: backfill it, show a brief, rank costly rules")
    ap.add_argument("--backfill", action="store_true", help="mine logs/history into the record (idempotent)")
    ap.add_argument("--agent", help="the agent whose brief (or costly rules) to show")
    ap.add_argument("--card", help="a card of the project, e.g. ONODE-60")
    ap.add_argument("--costly", metavar="PROJECT", help="rank the rules by the tries they cost on this project")
    ap.add_argument("--days", type=int, default=45, help="how far back --costly looks (default 45)")
    a = ap.parse_args(argv)
    if a.backfill:
        from core.history_recorder import _history_dir
        print(backfill(_history_dir()))
    if a.costly:
        rows = costly(a.costly, a.agent, days=a.days)
        print(f"{'lost':>5} {'passed':>6} {'median':>6} {'stuck':>5} {'last':>6}  agent · action · rule")
        for r in rows[:25]:
            print(f"{r['lost']:>5} {r['passed']:>6} {r['median']:>6} {r['stuck']:>5} "
                  f"{time.strftime('%d %b', time.localtime(r['last'])):>6}  "
                  f"{r['agent']} · {r['action']} · {r['sig'][:104]}")
    elif a.agent:
        print(brief(a.agent, a.card or "") or f"(nothing on record yet for {a.agent} on {a.card})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
