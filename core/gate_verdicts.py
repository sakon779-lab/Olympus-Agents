# -*- coding: utf-8 -*-
"""Every review gate's verdict, machine half and LLM half, on the artifact it judged (OLY-51, 21 Dec 2026).

Why: "Do Specialist Agents Help Code Verifiers?" (arXiv 2511.16708) measured LLM reviewers against labels
from running the code: specialists added 0.030 bits beyond the correctness reviewer, against 0.268 had
they been independent — the reviewer that works is the one that runs the code. Olympus kept no record
of which gate decided what, so it could not say whether its own LLM reviews earn their tokens.

What the gates are (read from the code, 21 Dec 2026):
- gate0 — card readiness, machine only (core/card_ready).
- gate1 / gate2 — design and test design: machine checks DECIDE; the LLM runs after they pass, as a
  non-blocking advisor (agents/themis review_design / review_tests).
- gate3 — code: the repo's declared gates (.olympus/gates.json) reject in every mode; rules-as-code can
  reject; otherwise the LLM reviewer decides.
- gate1-pre — Prometheus's own publish-time run of gate 1, before Iris (not the chain's gate).

One row per verdict: which ENGINE (code | llm), which CHECK, whether it was BLOCKING (decided the gate),
and the FINGERPRINT of the artifact it saw. Two engines judging the same fingerprint is the unit the
report compares: what each rejected that the other passed. Recording never changes a verdict and never
fails a gate (every error is swallowed).

    python -m core.gate_verdicts [PROJECT] [--days N] [--json]     the report
    python -m core.gate_verdicts --backfill                         history from logs/themis (idempotent)
"""
import glob
import hashlib
import json
import os
import re
import threading
import time
from collections import defaultdict
from typing import Optional

from core.config import settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATES = ("gate0", "gate1-pre", "gate1", "gate2", "gate3")
_local = threading.local()


def _dir() -> str:
    return os.getenv("GATE_VERDICTS_DIR") or os.path.join(ROOT, "logs", "gates")


def _path() -> str:
    return os.path.join(_dir(), "verdicts.jsonl")


def fingerprint(artifact) -> Optional[str]:
    """A short stable hash of what the gate judged (dicts by sorted keys); None for nothing."""
    if artifact is None or artifact == "":
        return None
    if not isinstance(artifact, str):
        artifact = json.dumps(artifact, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(artifact.encode("utf-8", "replace")).hexdigest()[:16]


def seen(artifact) -> None:
    """A review function names the artifact it is judging (this thread, until the next one)."""
    _local.fp = fingerprint(artifact)


def current_fingerprint() -> Optional[str]:
    return getattr(_local, "fp", None)


def _project(key: str) -> str:
    return str(key or "").split("-")[0].upper()


def load(path: Optional[str] = None) -> list:
    out = []
    try:
        with open(path or _path(), encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _round_no(rows: list, key: str, gate: str, fp: Optional[str]) -> int:
    """The nth distinct artifact of this card at this gate (1-based); a repeat of one already seen
    keeps its number."""
    order = []
    for r in rows:
        if r.get("issue_key") == key and r.get("gate") == gate:
            f = r.get("fingerprint") or f"@{r.get('decided_at')}"
            if f not in order:
                order.append(f)
    if fp and fp in order:
        return order.index(fp) + 1
    return len(order) + 1


_PG_DDL = """CREATE TABLE IF NOT EXISTS gate_verdicts (
    verdict_id   TEXT PRIMARY KEY,
    issue_key    TEXT,
    project      TEXT,
    round_no     INTEGER,
    gate         TEXT,
    engine       TEXT,
    check_name   TEXT,
    verdict      TEXT,
    blocking     BOOLEAN,
    reasons      TEXT,
    fingerprint  TEXT,
    run_id       TEXT,
    mode         TEXT,
    backfilled   BOOLEAN DEFAULT FALSE,
    decided_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS gate_verdicts_card_round ON gate_verdicts (issue_key, round_no);
CREATE INDEX IF NOT EXISTS gate_verdicts_gate ON gate_verdicts (gate);"""


def _to_pg(rows: list) -> None:
    if not rows or os.getenv("GATE_VERDICTS_PG", "1").strip().lower() in ("0", "false", "off", "no"):
        return
    try:
        from core.token_usage import _connect
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(_PG_DDL)
                for r in rows:
                    cur.execute(
                        "INSERT INTO gate_verdicts (verdict_id, issue_key, project, round_no, gate, engine, "
                        "check_name, verdict, blocking, reasons, fingerprint, run_id, mode, backfilled, decided_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s)) "
                        "ON CONFLICT (verdict_id) DO NOTHING",
                        (r["verdict_id"], r["issue_key"], r["project"], r["round_no"], r["gate"], r["engine"],
                         r["check"], r["verdict"], r["blocking"], json.dumps(r.get("reasons") or [], ensure_ascii=False),
                         r.get("fingerprint"), r.get("run_id"), r.get("mode"), bool(r.get("backfilled")),
                         float(r["decided_at"])))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — the jsonl is the record; Postgres is a copy for dashboards
        pass


def _is_eval() -> bool:
    """An eval drives the real gates with stubbed contracts and models on real-looking keys; its
    verdicts are fiction and stay out of the record unless it names a store of its own
    (GATE_VERDICTS_DIR). The test for "a real round" the lessons use (an LLM call was recorded) does
    not fit here: gate 0 and a machine reject decide before any LLM is called."""
    import sys
    if os.getenv("OLYMPUS_EVAL", "").strip().lower() in ("1", "true", "yes"):
        return True
    main = os.path.abspath(sys.argv[0] or "") if sys.argv else ""
    return os.sep + "evals" + os.sep in main


def record(issue_key: str, gate: str, verdict: str, engine: str, check: str = "", blocking: bool = True,
           reasons=None, artifact=None, fp: Optional[str] = None, mode: str = "", path: Optional[str] = None,
           backfilled: bool = False, decided_at: Optional[float] = None) -> Optional[dict]:
    """One verdict. `verdict` APPROVE/REJECT (PASS/FAIL and booleans are read as such). Never raises."""
    try:
        key = str(issue_key or "").strip().upper()
        if not key or os.getenv("GATE_VERDICTS", "1").strip().lower() in ("0", "false", "off", "no"):
            return None
        if path is None and not os.getenv("GATE_VERDICTS_DIR") and _is_eval():
            return None
        v = verdict if not isinstance(verdict, bool) else ("APPROVE" if verdict else "REJECT")
        v = "APPROVE" if str(v).strip().upper() in ("APPROVE", "PASS", "PASSED", "OK", "READY", "TRUE") else "REJECT"
        fp = fp or fingerprint(artifact) if artifact is not None else fp
        if fp is None and artifact is None:
            fp = current_fingerprint()
        run_id = None
        try:
            from core.agent_context import get_run_id
            run_id = get_run_id()
        except Exception:  # noqa: BLE001
            pass
        p = path or _path()
        rows = load(p)
        ts = float(decided_at or time.time())
        row = {"verdict_id": hashlib.sha256(f"{key}|{gate}|{engine}|{check}|{fp}|{ts}".encode()).hexdigest()[:20],
               "issue_key": key, "project": _project(key), "gate": gate, "engine": engine, "check": str(check)[:80],
               "verdict": v, "blocking": bool(blocking),
               "reasons": [str(x)[:300] for x in (reasons or [])][:12],
               "fingerprint": fp, "round_no": _round_no(rows, key, gate, fp), "run_id": run_id,
               "mode": mode or "", "backfilled": backfilled, "decided_at": ts}
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if not path and not os.getenv("GATE_VERDICTS_DIR"):
            _to_pg([row])
        return row
    except Exception:  # noqa: BLE001 — a measurement must never touch the gate it measures
        return None


# ───────────────────────────────────────────────────────────────── the report
def stats(project: Optional[str] = None, days: int = 365, now: Optional[float] = None,
          path: Optional[str] = None) -> dict:
    """Per gate: verdicts and rejects by engine; on artifacts BOTH engines judged, what each rejected
    alone (unique catch); flips (one engine gave the same artifact both verdicts)."""
    now = now or time.time()
    rows = [r for r in load(path) if float(r.get("decided_at") or 0) >= now - days * 86400
            and (not project or r.get("project") == project)]
    out = {}
    for gate in sorted({r.get("gate") for r in rows}, key=lambda g: GATES.index(g) if g in GATES else 99):
        g = [r for r in rows if r.get("gate") == gate]
        eng = defaultdict(lambda: {"verdicts": 0, "rejects": 0, "blocking_rejects": 0})
        for r in g:
            e = eng[r.get("engine")]
            e["verdicts"] += 1
            if r.get("verdict") == "REJECT":
                e["rejects"] += 1
                e["blocking_rejects"] += int(bool(r.get("blocking")))
        by_art = defaultdict(lambda: defaultdict(set))
        for r in g:
            if r.get("fingerprint"):
                by_art[(r.get("issue_key"), r.get("fingerprint"))][r.get("engine")].add(r.get("verdict"))
        both = {k: v for k, v in by_art.items() if "code" in v and "llm" in v}

        def rej(v, e):
            return "REJECT" in v[e]
        overlap = {"artifacts": len(both),
                   "code_only": sum(rej(v, "code") and not rej(v, "llm") for v in both.values()),
                   "llm_only": sum(rej(v, "llm") and not rej(v, "code") for v in both.values()),
                   "both": sum(rej(v, "code") and rej(v, "llm") for v in both.values())}
        for e in ("code", "llm"):
            tot = overlap[f"{e}_only"] + overlap["both"]
            overlap[f"{e}_unique_catch"] = round(overlap[f"{e}_only"] / tot, 3) if tot else None
        flips = sum(1 for v in by_art.values() for e in v.values() if len(e) == 2)
        cards = len({r.get("issue_key") for r in g})
        out[gate] = {"cards": cards, "engines": {k: dict(v) for k, v in eng.items()}, "overlap": overlap,
                     "flips": flips, "backfilled": sum(bool(r.get("backfilled")) for r in g)}
    return {"project": project, "days": days, "rows": len(rows), "gates": out}


def format_stats(st: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x * 100:.0f}%"   # noqa: E731
    lines = [f"Gate verdicts{' on ' + st['project'] if st['project'] else ''}, last {st['days']} day(s): "
             f"{st['rows']} verdict(s)"]
    if not st["gates"]:
        return lines[0] + "\n(nothing recorded yet)"
    for gate, g in st["gates"].items():
        lines.append(f"\n{gate}  ({g['cards']} card(s){', ' + str(g['backfilled']) + ' backfilled' if g['backfilled'] else ''})")
        for e, v in sorted(g["engines"].items()):
            lines.append(f"  {e:<5} {v['verdicts']:>5} verdicts · {v['rejects']:>4} rejects "
                         f"({pct(v['rejects'] / v['verdicts'] if v['verdicts'] else None)}) · "
                         f"{v['blocking_rejects']} of them decided the gate")
        o = g["overlap"]
        if o["artifacts"]:
            lines.append(f"  on {o['artifacts']} artifact(s) both judged: code alone rejected {o['code_only']}, "
                         f"LLM alone {o['llm_only']}, both {o['both']} — unique catch code "
                         f"{pct(o['code_unique_catch'])} · LLM {pct(o['llm_unique_catch'])}")
        if g["flips"]:
            lines.append(f"  flips: {g['flips']} artifact(s) got BOTH verdicts from the same engine (noise)")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────── history from logs/themis
_VERDICT_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ - \w+ - (?:\[Themis\] )?"
                           r"Themis\[(design|tests|code)\] (APPROVE|REJECT): (.*?) \| gaps=(.*)$")
_ADVISORY_LINE = re.compile(r"Themis\[(design|tests)\] advisory \(non-blocking\): (.*)$")
_KEY_IN_NAME = re.compile(r"([A-Z][A-Z0-9]+-\d+)")
# the summaries the machine paths write (agents/themis review_*): anything else is the LLM's own words
_MACHINE = re.compile(r"^(no contract|no Design Contract|empty change|no code change|failed structural gate|"
                      r"rules-as-code|structure \+ rules-as-code verified|bookkeeping revision|"
                      r"\d+ test cases present|delivered test cases changed|saved CSV fails|too few test cases|"
                      r"the contract drops literals|the contract ships a migration|"
                      r"breaks an endpoint that already ships|fake oracle)", re.IGNORECASE)
_GATE_OF = {"design": "gate1", "tests": "gate2", "code": "gate3"}


def backfill(log_dir: Optional[str] = None, path: Optional[str] = None) -> str:
    """Themis's verdicts since July, from its review logs. Engine inferred: gate 1/2's decision is the
    machine's unless its summary is not one the machine writes (an older era when the LLM decided);
    gate 3's is the machine's only on its own summaries. An advisory line is the LLM advisor's REJECT;
    a machine APPROVE with no advisory line had the advisor approve. No fingerprint (unknown then).
    Idempotent: a log file already read is skipped."""
    log_dir = log_dir or os.path.join(ROOT, "logs", "themis")
    p = path or _path()
    done = {r.get("source") for r in load(p) if r.get("backfilled")}
    new_rows, files = [], 0
    for f in sorted(glob.glob(os.path.join(log_dir, "*.log"))):
        name = os.path.basename(f)
        if name in done:
            continue
        m = _KEY_IN_NAME.search(name)
        if not m:
            continue
        key = m.group(1)
        try:
            text = open(f, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        files += 1
        for i, line in enumerate(text):
            v = _VERDICT_LINE.search(line)
            if not v:
                continue
            when = time.mktime(time.strptime(v.group(1), "%Y-%m-%d %H:%M:%S"))
            cp, verdict, summary, gaps = v.group(2), v.group(3), v.group(4), v.group(5)
            gate = _GATE_OF[cp]
            machine = bool(_MACHINE.match(summary.strip()))
            engine = "code" if machine else "llm"
            row = {"verdict_id": hashlib.sha256(f"{name}|{i}".encode()).hexdigest()[:20], "issue_key": key,
                   "project": _project(key), "gate": gate, "engine": engine,
                   "check": summary[:80] if machine else "judge", "verdict": verdict, "blocking": True,
                   "reasons": [gaps[:300]] if gaps not in ("[]", "") else [], "fingerprint": None,
                   "round_no": None, "run_id": None, "mode": "", "backfilled": True, "source": name,
                   "decided_at": when}
            new_rows.append(row)
            if gate in ("gate1", "gate2") and machine and verdict == "APPROVE":
                adv = next((_ADVISORY_LINE.search(x) for x in text[i + 1:i + 4] if _ADVISORY_LINE.search(x)), None)
                new_rows.append(dict(row, verdict_id=row["verdict_id"] + "a", engine="llm", check="advisor",
                                     verdict="REJECT" if adv else "APPROVE", blocking=False,
                                     reasons=[adv.group(2)[:300]] if adv else []))
    # round numbers in time order per card and gate (each review = one artifact; none is known)
    order = defaultdict(int)
    for r in sorted(new_rows, key=lambda r: r["decided_at"]):
        if r["engine"] == "code" or r["check"] == "judge":
            order[(r["issue_key"], r["gate"])] += 1
        r["round_no"] = max(1, order[(r["issue_key"], r["gate"])])
    if new_rows:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            for r in sorted(new_rows, key=lambda r: r["decided_at"]):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        if not path and not os.getenv("GATE_VERDICTS_DIR"):
            _to_pg(new_rows)
    return f"backfill: {len(new_rows)} verdict(s) from {files} review log(s)"


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Review gates' verdicts by engine (OLY-51)")
    ap.add_argument("project", nargs="?", help="a project prefix, e.g. ONODE")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--backfill", action="store_true", help="read logs/themis into the record (idempotent)")
    a = ap.parse_args(argv)
    if a.backfill:
        print(backfill())
        return 0
    st = stats(a.project.upper() if a.project else None, days=a.days)
    print(json.dumps(st, ensure_ascii=False, indent=1) if a.json else format_stats(st))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
