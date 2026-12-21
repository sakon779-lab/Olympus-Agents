# -*- coding: utf-8 -*-
"""Which guardrail refused what, and which ones have not refused anything for a long time (OLY-52, 21 Dec 2026).

Why: the morning brief's reading of "The Political Economy of Multi-Agent Governance" (Anthropic Societal
Impacts): over 50,000 Claude Code sessions with subagents, rules were added in more than 1 in 5 sessions
and removed in about 1 in 100; internal rule sets grew by a median 1,200% in three weeks. Olympus's
registry (core/guardrails.py) went from 48 guardrails on 1 Nov 2026 to 119 on 21 Dec, and none was ever
removed. A refusal never said WHICH guardrail made it, so nobody could tell a guardrail that still earns
its place from one nothing has met since the incident that made it.

Each refusal at a point that knows its guardrail id is a row: the hook-based guards (core/guard_runtime),
the write guards (core/tools/file_ops._policed), the Definition-of-Done checks (agents/hephaestus), the
contract gates (agents/prometheus._policy_gate), gate 0, gate 2's advisor round, and Themis's machine
rejects. `outcome` = block (it refused) | advisory (the project's policy turned the refusal into a note)
| rewrite | note.

The report sorts every registered guardrail into: firing · dormant (measured, nothing in the window,
and the record covers the window) · too early to say · not measured (it refuses inside its own code with
no id — add `guard_fires.fired("<id>")` there when you touch it). A platform invariant
(core/policy.INVARIANTS) is insurance: dormant is its normal state, it is never a removal candidate.
Nothing here removes or relaxes a guardrail; a dormant one is a question for a person.

    python -m core.guard_fires [--days N] [--json]
"""
import glob
import json
import os
import re
import time
from collections import defaultdict
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _path() -> str:
    return os.path.join(os.getenv("GUARD_FIRES_DIR") or os.path.join(ROOT, "logs", "lessons"), "guard_fires.jsonl")


def fired(gid: str, outcome: str = "block", agent: Optional[str] = None, key: Optional[str] = None,
          detail: str = "") -> bool:
    """One refusal by guardrail `gid`. Never raises; an eval's fiction stays out of the record."""
    try:
        if not gid or os.getenv("GUARD_FIRES", "1").strip().lower() in ("0", "false", "off", "no"):
            return False
        if not os.getenv("GUARD_FIRES_DIR"):
            from core.gate_verdicts import _is_eval
            if _is_eval():
                return False
        if agent is None:
            try:
                from core.config import settings
                agent = settings.CURRENT_AGENT_NAME
            except Exception:  # noqa: BLE001
                agent = None
        if key is None:
            try:
                from core.agent_context import get_issue_key
                key = get_issue_key()
            except Exception:  # noqa: BLE001
                key = None
        key = str(key or "").strip().upper()
        row = {"ts": time.time(), "gid": gid, "outcome": outcome, "agent": agent or "",
               "card": key, "project": key.split("-")[0] if key else "", "detail": str(detail or "")[:200]}
        p = _path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception:  # noqa: BLE001 — a measurement never touches the guard it measures
        return False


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


# where a refusal reaches this module, by the shape of the call — read from the source, so a guard
# moved onto a choke point is measured without a second list to keep in step
_CALL_IDS = re.compile(r"(?:\b_policed|\b_policy_gate|\b_dod_policed|\bfired|\b_fired)\(\s*[\"']([a-z]+\.[a-z_]+)[\"']")
_THEMIS_REVIEW_IDS = ("review.design", "review.tests", "review.code")   # via core/gate_verdicts' machine rejects


def measured(root: str = ROOT) -> set:
    """The guardrails whose refusals are recorded: every id a choke point is called with in the code,
    every hook-based guardrail (core/guard_runtime records them all), Themis's three reviews."""
    from core.guardrails import REGISTRY
    src = []
    for pat in ("core/**/*.py", "agents/**/*.py", "a2a/*.py"):
        for p in glob.glob(os.path.join(root, pat), recursive=True):
            if os.path.basename(p) == "guard_fires.py":
                continue
            try:
                src.append(open(p, encoding="utf-8").read())
            except OSError:
                continue
    ids = set(_CALL_IDS.findall("\n".join(src)))
    ids |= {g for g, v in REGISTRY.items() if v.hooks}
    ids |= set(_THEMIS_REVIEW_IDS)
    return ids & set(REGISTRY)


def report(days: int = 30, now: Optional[float] = None, path: Optional[str] = None,
           measured_ids: Optional[set] = None) -> dict:
    from core.guardrails import REGISTRY
    from core.policy import INVARIANTS
    now = now or time.time()
    since = now - days * 86400
    rows = load(path)
    first = min((float(r.get("ts") or now) for r in rows), default=None)
    covered = first is not None and first <= since
    meas = measured() if measured_ids is None else measured_ids
    hits = defaultdict(lambda: {"block": 0, "advisory": 0, "rewrite": 0, "note": 0, "cards": set(), "last": 0.0})
    for r in rows:
        if float(r.get("ts") or 0) < since:
            continue
        h = hits[r.get("gid")]
        h[r.get("outcome") if r.get("outcome") in ("block", "advisory", "rewrite", "note") else "block"] += 1
        if r.get("card"):
            h["cards"].add(r["card"])
        h["last"] = max(h["last"], float(r.get("ts") or 0))
    out = {"days": days, "since_first_record": first, "window_covered": covered,
           "firing": [], "dormant": [], "too_early": [], "not_measured": [], "invariants_quiet": []}
    for gid, g in sorted(REGISTRY.items()):
        h = hits.get(gid)
        if h and any(h[k] for k in ("block", "advisory", "rewrite", "note")):
            out["firing"].append({"id": gid, "kind": g.kind, "block": h["block"], "advisory": h["advisory"],
                                  "rewrite": h["rewrite"], "note": h["note"], "cards": len(h["cards"]),
                                  "last": h["last"]})
        elif gid not in meas:
            out["not_measured"].append({"id": gid, "kind": g.kind})
        elif gid in INVARIANTS:
            out["invariants_quiet"].append({"id": gid, "kind": g.kind})
        elif covered:
            out["dormant"].append({"id": gid, "kind": g.kind, "why": g.why})
        else:
            out["too_early"].append({"id": gid, "kind": g.kind})
    out["firing"].sort(key=lambda r: -(r["block"] + r["advisory"] + r["rewrite"] + r["note"]))
    out["counts"] = {"registered": len(REGISTRY), "measured": len(meas),
                     **{k: len(out[k]) for k in ("firing", "dormant", "too_early", "not_measured", "invariants_quiet")}}
    return out


def format_report(rep: dict) -> str:
    c = rep["counts"]
    when = time.strftime("%d %b %Y", time.localtime(rep["since_first_record"])) if rep["since_first_record"] else "—"
    lines = [f"Guardrails: {c['registered']} registered, {c['measured']} measured (refusals recorded since {when}). "
             f"Window: last {rep['days']} day(s)"
             + ("" if rep["window_covered"] else " — the record is younger than the window: nothing can be called "
                                                 "dormant yet"),
             f"  firing {c['firing']} · dormant {c['dormant']} · too early {c['too_early']} · "
             f"quiet invariants {c['invariants_quiet']} · not measured {c['not_measured']}", ""]
    if rep["firing"]:
        lines.append("firing (refusals in the window):")
        for r in rep["firing"][:40]:
            parts = [f"{r[k]} {k}" for k in ("block", "advisory", "rewrite", "note") if r[k]]
            lines.append(f"  {r['id']:<42} {', '.join(parts)} · {r['cards']} card(s) · last "
                         f"{time.strftime('%d %b', time.localtime(r['last']))}")
    if rep["dormant"]:
        lines += ["", "dormant — measured, and nothing refused in the window (a question for a person: still needed?):"]
        lines += [f"  {r['id']:<42} {r['kind']:<10} born of: {str(r['why'])[:90]}" for r in rep["dormant"]]
    if rep["invariants_quiet"]:
        lines += ["", "platform invariants that did not fire (insurance — never a removal candidate): "
                  + ", ".join(r["id"] for r in rep["invariants_quiet"])]
    if rep["not_measured"]:
        lines += ["", f"not measured ({len(rep['not_measured'])}): they refuse inside their own code with no id — "
                  "call core.guard_fires.fired(\"<id>\") at the refusal when you next touch one:",
                  "  " + ", ".join(r["id"] for r in rep["not_measured"])]
    return "\n".join(lines)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Which guardrails fire, which are dormant (OLY-52)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rep = report(days=a.days)
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=list) if a.json else format_report(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
