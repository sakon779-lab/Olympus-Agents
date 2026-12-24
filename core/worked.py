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


_FENCE = re.compile(r"```[\w+-]*\n(.*?)```", re.S)
_DETACHED = {"LAST_CODE_BLOCK", "LAST_CSS_BLOCK", "LAST_MD_BLOCK"}
_ACTION_IN = re.compile(r'"action"\s*:')


def _parse(text) -> tuple:
    """(action, args) of an assistant reply — the loop's own parser first, a pattern as the fallback.
    An argument sent as LAST_CODE_BLOCK (the reference pattern) is the reply's last fenced block:
    the diff of a fix must see what was really sent, not the placeholder twice."""
    text = str(text or "")
    try:
        from core.parser import extract_all_jsons
        for j in extract_all_jsons(text) or []:
            if isinstance(j, dict) and j.get("action"):
                args = j.get("args") if isinstance(j.get("args"), dict) else {}
                if isinstance(args.get("args"), dict):      # a model that nested its args once more
                    args = dict(args["args"], **{k: v for k, v in args.items() if k != "args"})
                # a fence that holds the action JSON itself is the call, not the content it carries
                # (ONODE-78/80: the recall showed the refused call's own JSON as its "code")
                blocks = [b for b in _FENCE.findall(text) if not _ACTION_IN.search(b)]
                if not blocks:
                    # a placeholder with nothing to point at is what the loop refuses: say so, so the
                    # fix reads "the block was missing", not a placeholder turned into code
                    args = {k: (f"{v.strip()} (no fenced block in this reply)"
                                if isinstance(v, str) and v.strip() in _DETACHED else v)
                            for k, v in args.items()}
                if blocks:
                    if any(isinstance(v, str) and v.strip() in _DETACHED for v in args.values()):
                        args = {k: (blocks[-1] if isinstance(v, str) and v.strip() in _DETACHED else v)
                                for k, v in args.items()}
                    elif "content" not in args:
                        # Athena's save sends only the filename; the rows ride the reply's block
                        args = dict(args, **{BLOCK: blocks[-1]})
                return str(j["action"]), args
    except Exception:  # noqa: BLE001
        pass
    return L._action_of(text), {}


FIX_LINES = 14
BLOCK = "(fenced block)"
# arguments that name WHAT a call works on: an accepted call on another file, row or finding is the
# agent moving on, not the refused call put right — no fix to learn from
_IDENTITY = ("file_path", "path", "filename", "finding_id", "case_id", "issue_key", "endpoint")


def _lines(args: dict) -> list:
    """A call's arguments as diffable lines: a text value line by line under its key (a change in
    the middle of a long description is one line, not a 200-character head that never differs)."""
    out = []
    for k in sorted(args or {}):
        v = args[k]
        if isinstance(v, str) and "\n" in v:
            out.append(f"{k}:")
            out.extend("  " + ln for ln in v.splitlines())
        else:
            try:
                out.extend(f"{k}: {ln}" for ln in json.dumps(v, ensure_ascii=False, indent=1, sort_keys=True,
                                                             default=str).splitlines())
            except (TypeError, ValueError):
                out.append(f"{k}: {v}")
    return out


def _case_rows(args: dict):
    """The test-design rows a call carries ({CaseID: row}), or None when it carries none. A deleted
    row diffed line by line filled the whole budget with its own fields and said nothing of what the
    save changed (ONODE-78's recovery read as nine '-' lines of one row)."""
    for k in (BLOCK, "content"):
        v = (args or {}).get(k)
        try:
            rows = json.loads(v) if isinstance(v, str) else v
        except ValueError:
            continue
        if isinstance(rows, list) and rows and all(isinstance(r, dict) and r.get("CaseID") for r in rows):
            return {str(r["CaseID"]).strip(): r for r in rows}
    return None


def _cell(v) -> str:
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    return s if len(s) <= 110 else s[:107] + "…"


def _rows_diff(a: dict, b: dict) -> list:
    """Row by row: a row left out, a row added, and for a row in both each field that changed."""
    out = []
    gone = [cid for cid in a if cid not in b]
    if len(gone) > 3:     # the accepted save carried fewer rows: what a partial amendment looks like
        out.append(f"- {len(gone)} rows left out of the save ({gone[0]} … {gone[-1]}) — "
                   f"it carried only the rows it changed")
    else:
        out += [f"- {cid} left out (Covers {_cell(a[cid].get('Covers')) or '—'})" for cid in gone]
    for cid, r in b.items():
        if str(r.get("retire")).lower() in ("true", "1"):
            out.append(f"+ {cid} retired")
            continue
        if cid not in a:
            out.append(f"+ {cid} added (Covers {_cell(r.get('Covers')) or '—'})")
            continue
        old = a[cid]
        for f in sorted(set(old) | set(r)):
            if _cell(old.get(f)) != _cell(r.get(f)):
                out.append(f"~ {cid} {f}: {_cell(old.get(f)) or '(none)'} → {_cell(r.get(f)) or '(none)'}")
    return out[:FIX_LINES]


def fix_diff(refused: dict, accepted: dict) -> list:
    """What the accepted call changed from the last refused one: the -/+ lines of a diff of the two
    calls' arguments, at most FIX_LINES of them, each cut at 200 characters. [] when they are the
    same (something else in the round made the difference) or name a different target."""
    import difflib
    refused, accepted = refused or {}, accepted or {}
    for k in _IDENTITY:
        if k in refused and k in accepted and str(refused[k]).strip() != str(accepted[k]).strip():
            return []
    rows_a, rows_b = _case_rows(refused), _case_rows(accepted)
    if rows_a is not None and rows_b is not None:
        return _rows_diff(rows_a, rows_b)
    out = []
    for ln in difflib.unified_diff(_lines(refused), _lines(accepted), n=0, lineterm=""):
        if ln.startswith(("---", "+++", "@@")):
            continue
        out.append(ln[:200])
        if len(out) >= FIX_LINES:
            break
    return out


def exchanges(msgs: list, start: int = 0):
    """(action, args, the tool's answer) for every assistant action a tool answered, msgs[start:] on —
    and every action the LOOP refused before any tool ran ("🛑 ERROR: You used 'LAST_CODE_BLOCK' but
    didn't write a Markdown block…"), which is not framed as Tool Output. core/lessons counted those
    (41 on Hephaestus over 15 ONODE cards by 20 Dec 2026) while this record saw none, so no fix for
    them was ever kept and REM had nothing to show."""
    for i in range(max(1, start), len(msgs)):
        a, u = msgs[i - 1], msgs[i]
        if a.get("role") != "assistant" or u.get("role") != "user":
            continue
        body = str(u.get("content") or "")
        m = L._FRAME.match(body)
        if not m and not L._REFUSAL.match(body):
            continue
        action, args = _parse(a.get("content"))
        if action:
            yield action, args, body[m.end():] if m else body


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
                streaks.setdefault(_LAST, {})[action] = args
        elif action in streaks:
            tries = streaks.pop(action)
            out.extend(_settle(action, tries, True))
            diff = fix_diff((streaks.get(_LAST) or {}).pop(action, {}), args)
            if diff:            # the recovery itself, for the round that meets the same rule (REM)
                out.append({"k": "fix", "action": action, "tries": len(tries), "diff": diff,
                            "sigs": list(dict.fromkeys(s for sigs in tries for s in sigs))[:10]})
    return out


_LAST = "\0last_refused"       # streaks' slot for each action's last refused arguments (not an action)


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
        if action == _LAST:
            continue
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
            # layout, "tests/<KEY>.spec.ts", not twenty facts about twenty cards — but only a file
            # named after the round's OWN card (24 Dec 2026, ONODE-94). Folding every card's key
            # into one "<KEY>" told Athena "test_designs/<KEY>.csv (17)"; she read it as "the
            # CSVs", opened twenty other cards' files one per turn and hit max_steps without a
            # row. Another card's file is that card's business, not a fact about the layout.
            text = str(what)
            keys = {m.group(0).upper() for m in own.finditer(text)}
            if keys and keys != {str(card or "").upper()}:
                continue
            reads[own.sub("<KEY>", text)].add(card)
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
        # "<KEY>" is each round's OWN card: say this round's key, never a placeholder a model can
        # read as "every card's file" (ONODE-94)
        me = str(key or "").strip().upper()
        shown = [(p.replace("<KEY>", me) if me else p, n) for p, n in s["files"]]
        parts.append("Files they read (cards; a file named after a card was that round's OWN card — "
                     "here, this card's): " + " · ".join(f"{p} ({n})" for p, n in shown))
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


SHARE_AFTER = 2          # distinct OTHER cards a fix must have helped on before every project sees it
DISCREDIT_AFTER = 2      # recalls it did not help, with none that did, before it is no longer shown


def _verified(rows: list) -> set:
    """(agent, run) of the rounds that finished well — a fix from a round that ended BLOCKED or
    failed may be a dead end (S-Code, arXiv 2612.07455: an Experience reaches later sessions only
    after it is approved; here the round's own verdict approves it, with no LLM)."""
    last = {}
    for r in rows:                                   # a continued job: its latest verdict stands
        if r.get("k") == "round":
            last[(L.who(r.get("agent")), r.get("run"))] = bool(r.get("ok"))
    return {k for k, ok in last.items() if ok}


def is_verified(fix: dict, verified: set) -> bool:
    if "verified" in fix:                       # mined from history: its file's verdict rode along
        return bool(fix["verified"])
    return (L.who(fix.get("agent")), fix.get("run")) in verified


def outcomes(rows: list) -> dict:
    """{(action, sig, fix card): {"helped": {cards it helped on}, "missed": n}} — what each recall did:
    the next call of the same action accepted (helped) or refused for the same rule again (missed).
    These are S-Code's evaluators: rounds other than the one the fix came from."""
    out = defaultdict(lambda: {"helped": set(), "missed": 0})
    for r in rows:
        if r.get("k") not in ("helped", "missed"):
            continue
        for fc in r.get("fix_cards") or []:
            o = out[(r.get("action"), r.get("sig"), fc)]
            if r["k"] == "helped" and r.get("card") and r.get("card") != fc:
                o["helped"].add(r.get("card"))
            elif r["k"] == "missed":
                o["missed"] += 1
    return dict(out)


def fixes(agent: str, project: str, action: str, sig: str, days: int = 90, now: Optional[float] = None,
          path: Optional[str] = None, top: int = 2) -> list:
    """The recorded recoveries of this rule worth showing, best first, one per card: fixes of this
    agent on this project from rounds that finished well, plus SHARED ones — a fix that helped on
    SHARE_AFTER other cards is shown to every project and every agent meeting the same rule (S-Code's
    shared Skill: published once two evaluators besides its publisher report results). A fix whose
    recalls missed DISCREDIT_AFTER times and never helped is not shown. Each row gains `helped`
    (cards) and `shared`."""
    now = now or time.time()
    since = now - days * 86400
    every = [r for r in L._load(path or _path()) if float(r.get("ts") or 0) >= since]
    verified, outs = _verified(every), outcomes(every)
    me = L.who(agent)
    cands = []
    for r in every:
        if r.get("k") != "fix" or r.get("action") != action or sig not in (r.get("sigs") or []):
            continue
        if not is_verified(r, verified):
            continue
        o = outs.get((action, sig, r.get("card")), {"helped": set(), "missed": 0})
        if o["missed"] >= DISCREDIT_AFTER and not o["helped"]:
            continue
        shared = len(o["helped"]) >= SHARE_AFTER
        local = L.who(r.get("agent")) == me and r.get("project") == project
        if local or shared:
            cands.append(dict(r, helped=sorted(o["helped"]), shared=shared and not local))
    cands.sort(key=lambda r: (-len(r["helped"]), -float(r.get("ts") or 0)))
    out, seen = [], set()
    for r in cands:
        if r.get("card") in seen:
            continue
        seen.add(r.get("card"))
        out.append(r)
        if len(out) >= top:
            break
    return out


def jit_recall(agent: str, key: str, action: str, sig: str, **kw) -> tuple:
    """(note, the cards whose fixes it shows) for core/guard_runtime's recall. ("", []) without a record."""
    project = L._project(key)
    fs = fixes(agent, project, action, sig, **kw) if project else []
    if not fs:
        return "", []
    parts = [f"💡 How earlier rounds got past this refusal (Olympus's record of rounds that finished, shown once "
             f"per round). Each is the diff from the last refused `{action}` to the accepted one — what worked "
             f"there, not an instruction; the rule above decides:"]
    for f in fs:
        when = time.strftime("%d %b", time.localtime(float(f.get("ts") or 0)))
        tries = f.get("tries")
        proof = f"; helped {len(f['helped'])} later round(s)" if f.get("helped") else ""
        whose = f" — {f.get('agent')}, shared across projects" if f.get("shared") else ""
        parts.append(f"- {f.get('card') or '?'} ({when}, accepted after {tries or '?'} refused "
                     f"{'try' if tries == 1 else 'tries'}{proof}{whose}):\n"
                     + "\n".join("    " + d for d in f.get("diff") or []))
    return "\n".join(parts), [f.get("card") for f in fs]


def jit_note(agent: str, key: str, action: str, sig: str, **kw) -> str:
    return jit_recall(agent, key, action, sig, **kw)[0]


def record_outcome(agent: str, key: str, action: str, sig: str, fix_cards: list, helped: bool,
                   path: Optional[str] = None) -> int:
    """One evaluator's report: after a recall, the same action was accepted (helped) or refused for
    the same rule again (missed). Kept only when the round's facts are (lessons.recordable)."""
    if not L.recordable(agent):
        return 0
    return _write([{"ts": time.time(), "agent": L.who(agent), "project": L._project(key), "card": key,
                    "k": "helped" if helped else "missed", "action": action, "sig": sig,
                    "fix_cards": list(fix_cards)}], path)


def record_recall(agent: str, key: str, action: str, sig: str, fix_cards: list,
                  path: Optional[str] = None) -> int:
    """The recall gate opened: this round met the rule for the LESSONS_JIT_AFTER-th time. `fix_cards`
    = the cards whose fixes were shown; [] = the record had none to show. Kept only when the round's
    facts are (lessons.recordable)."""
    if not L.recordable(agent):
        return 0
    return _write([{"ts": time.time(), "agent": L.who(agent), "project": L._project(key), "card": key,
                    "k": "recall", "action": action, "sig": sig, "fix_cards": list(fix_cards or []),
                    "shown": bool(fix_cards)}], path)


# REM's recall went live on 20 Dec 2026 (6f2ecce); a struggle before that had nothing shown to it
REM_SINCE = time.mktime((2026, 12, 20, 0, 0, 0, 0, 0, -1))


def baseline(rows: list, until: float = REM_SINCE) -> dict:
    """What happened WITHOUT a recall, from the record before REM: of the rounds that met a rule a
    second time (a pass or stuck row with tries >= 2 — the moment the gate opens now), how often the
    very next try was accepted (tries == 2). The same question `helped` answers after a recall, so
    the two rates compare. {(agent, action, sig): [judged, next_accepted]} + "__all__"."""
    out = defaultdict(lambda: [0, 0])
    for r in rows:
        if r.get("k") not in ("pass", "stuck") or float(r.get("ts") or 0) >= until:
            continue
        n = int(r.get("tries") or 0)
        if n < 2:
            continue
        ok = r.get("k") == "pass" and n == 2
        for key in ((L.who(r.get("agent")), r.get("action"), r.get("sig")), "__all__"):
            out[key][0] += 1
            out[key][1] += int(ok)
    return dict(out)


def recall_stats(project: Optional[str] = None, days: int = 90, now: Optional[float] = None,
                 path: Optional[str] = None) -> dict:
    """REM's numbers, for people: how often the gate opened, how often there was something to show,
    and what followed each showing. Per (agent, action, rule):
      opened  — the round met the rule a second time (`recall` rows)
      shown   — the record had fixes to show
      empty   — it had none (the coverage gap: struggle with nothing on record)
      helped  — the next call of the same action was accepted
      missed  — it was refused for the same rule again
      open    — shown, and no verdict yet (the round never called that action again)
    plus the totals and, per fix card, how often its fix helped."""
    now = now or time.time()
    since = now - days * 86400
    every = [r for r in L._load(path or _path()) if not project or r.get("project") == project]
    rows = [r for r in every if float(r.get("ts") or 0) >= since]
    base = baseline(every)
    per = defaultdict(lambda: {"opened": 0, "shown": 0, "empty": 0, "helped": 0, "missed": 0, "cards": set()})
    fixers = defaultdict(lambda: {"helped": 0, "missed": 0})
    for r in rows:
        k = r.get("k")
        if k not in ("recall", "helped", "missed"):
            continue
        p = per[(L.who(r.get("agent")), r.get("action"), r.get("sig"))]
        if r.get("card"):
            p["cards"].add(r.get("card"))
        if k == "recall":
            p["opened"] += 1
            p["shown" if r.get("shown") else "empty"] += 1
        else:
            p[k] += 1
            for fc in r.get("fix_cards") or []:
                fixers[fc][k] += 1
    rules = []
    for (agent, action, sig), p in per.items():
        # an outcome recorded before recalls were counted (20 Dec 2026) still proves a showing
        p["shown"] = max(p["shown"], p["helped"] + p["missed"])
        p["opened"] = max(p["opened"], p["shown"] + p["empty"])
        p["open"] = p["shown"] - p["helped"] - p["missed"]
        b = base.get((agent, action, sig), [0, 0])
        rules.append(dict(p, agent=agent, action=action, sig=sig, cards=sorted(p["cards"]),
                          before_judged=b[0], before_next_ok=b[1]))
    rules.sort(key=lambda r: (-r["opened"], -r["helped"]))
    tot = {f: sum(r[f] for r in rules) for f in ("opened", "shown", "empty", "helped", "missed", "open")}
    judged = tot["helped"] + tot["missed"]
    tot["help_rate"] = round(tot["helped"] / judged, 3) if judged else None
    tot["coverage"] = round(tot["shown"] / tot["opened"], 3) if tot["opened"] else None
    b = base.get("__all__", [0, 0])
    tot["before_judged"], tot["before_next_ok"] = b
    tot["before_rate"] = round(b[1] / b[0], 3) if b[0] else None
    return {"totals": tot, "rules": rules, "fixes": {k: dict(v) for k, v in sorted(fixers.items())},
            "days": days, "project": project}


def format_recall_stats(st: dict) -> str:
    t = st["totals"]
    pct = lambda x: "—" if x is None else f"{x * 100:.0f}%"   # noqa: E731
    head = (f"REM over the last {st['days']} day(s){' on ' + st['project'] if st['project'] else ''}: "
            f"the gate opened {t['opened']}×, something to show {t['shown']}× (coverage {pct(t['coverage'])}), "
            f"helped {t['helped']} · missed {t['missed']} · no verdict yet {t['open']} "
            f"(help rate {pct(t['help_rate'])} of judged)\n"
            f"before REM (record up to 20 Dec 2026): of {t['before_judged']} second refusals of a rule in a round, "
            f"the next try passed {t['before_next_ok']} times ({pct(t['before_rate'])}) — the rate a recall must beat")
    if not st["rules"]:
        return head + "\n(nothing recorded yet)"
    lines = [head, "", f"{'opened':>6} {'shown':>5} {'empty':>5} {'helped':>6} {'missed':>6} {'before':>8}  "
                       f"agent · action · rule"]
    for r in st["rules"][:30]:
        before = f"{r['before_next_ok']}/{r['before_judged']}" if r["before_judged"] else "—"
        lines.append(f"{r['opened']:>6} {r['shown']:>5} {r['empty']:>5} {r['helped']:>6} {r['missed']:>6} {before:>8}  "
                     f"{r['agent']} · {r['action']} · {str(r['sig'])[:96]}  [{', '.join(r['cards'][:4])}]")
    if st["fixes"]:
        lines += ["", "fixes by the card they came from: " + "; ".join(
            f"{k} helped {v['helped']}, missed {v['missed']}" for k, v in st["fixes"].items())]
    return "\n".join(lines)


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


def backfill_fixes(history_dir: str, out_path: Optional[str] = None, agents=None) -> dict:
    """Only the `fix` rows, mined from logs/history (the rows before 20 Dec 2026 carry none). Each file
    once, tagged src="fix:<file>" — independent of backfill(), which skips the files it has mined."""
    from core.history_recorder import load
    out_path = out_path or _path()
    done = {r.get("src") for r in L._load(out_path) if str(r.get("src") or "").startswith("fix:")}
    stats = {"files": 0, "skipped": 0, "fixes": 0}
    for p in sorted(glob.glob(os.path.join(history_dir, "*.jsonl"))):
        name = os.path.basename(p)
        if "fix:" + name in done:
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
        ok = L._action_of(calls[-1].get("response")) == "task_complete"
        rows = [dict(r, verified=ok) for r in digest(exchanges(pairs), {}) if r.get("k") == "fix"]
        stats["files"] += 1
        if rows:
            stats["fixes"] += _write(_stamp(rows, agent, key, name, ts, src="fix:" + name), out_path)
        else:           # mined, nothing to keep: the marker keeps the next run from mining it again
            _write(_stamp([{"k": "fix-none"}], agent, key, name, ts, src="fix:" + name), out_path)
    return stats


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="What finished rounds did: backfill it, show a brief, rank costly rules")
    ap.add_argument("--backfill", action="store_true", help="mine logs/history into the record (idempotent)")
    ap.add_argument("--agent", help="the agent whose brief (or costly rules) to show")
    ap.add_argument("--card", help="a card of the project, e.g. ONODE-60")
    ap.add_argument("--costly", metavar="PROJECT", help="rank the rules by the tries they cost on this project")
    ap.add_argument("--days", type=int, default=45, help="how far back --costly looks (default 45)")
    ap.add_argument("--recall", nargs="?", const="", metavar="PROJECT",
                    help="REM's numbers: gate opened / shown / helped / missed (optionally one project)")
    ap.add_argument("--json", action="store_true", help="with --recall: the numbers as JSON")
    ap.add_argument("--backfill-fixes", action="store_true",
                    help="mine logs/history for the recoveries (fix rows) alone (idempotent)")
    a = ap.parse_args(argv)
    if a.backfill:
        from core.history_recorder import _history_dir
        print(backfill(_history_dir()))
    if a.backfill_fixes:
        from core.history_recorder import _history_dir
        print(backfill_fixes(_history_dir()))
    if a.recall is not None:
        st = recall_stats(a.recall or None, days=a.days)
        if a.json:
            import json
            print(json.dumps(st, ensure_ascii=False, indent=1))
        else:
            print(format_recall_stats(st))
        return 0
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
