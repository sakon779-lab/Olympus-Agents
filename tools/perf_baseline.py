# -*- coding: utf-8 -*-
"""A person approves an endpoint's capacity baseline — the number load / endurance / spike are made of.

    python -m tools.perf_baseline [KEY|PROJECT]                     # baselines + the latest stress runs
    python -m tools.perf_baseline ONODE-76 --approve perf-1a2b3c4d5e [--note "…"]
    python -m tools.perf_baseline ONODE-76 --approve latest

`--approve` takes a STRESS run kept in logs/perf/runs.jsonl and writes its capacity for each endpoint
to logs/perf/baselines.jsonl (append-only: the history of who approved what stays). Nothing else
writes there — not an agent, not the nightly job: a baseline that follows every regression down would
never let one show (core/perf_profiles).
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _stress_runs(scope: str):
    from core import perf_results as pr
    return [r for r in pr.runs(scope) if r.get("profile") == "stress"]


def show(scope: str) -> str:
    from core import perf_profiles as pp
    lines = []
    base = pp.baselines()
    rows = [r for (k, _e), r in sorted(base.items()) if not scope or k == scope or k.startswith(scope + "-")]
    lines.append(f"approved baselines ({len(rows)}):")
    for r in rows:
        lines.append(f"  {r['issue_key']:<10} {r['endpoint']:<28} {r['rps']:>7} req/s  from {r['run_id']} · "
                     f"{r['approved_by']} {r['ts']}" + (f" · {r['note']}" if r.get("note") else ""))
    runs = _stress_runs(scope)[-10:]
    lines.append(f"\nlatest stress runs ({len(runs)}):")
    for r in runs:
        for b in r.get("budgets") or []:
            cur = base.get((r["issue_key"], b["endpoint"]))
            lines.append(f"  {r['id']}  {r['ts']}  {r['issue_key']:<10} {b['endpoint']:<28} capacity "
                         f"{b.get('capacity_rps')} req/s (p95 {b.get('p95_ms') and round(b['p95_ms'], 1)} ms at it) · "
                         f"{b.get('status')}" + (f" · baseline now {cur['rps']}" if cur else ""))
    return "\n".join(lines)


def approve(key: str, run_id: str, by: str, note: str = "") -> str:
    from core import perf_profiles as pp
    key = key.upper()
    runs = [r for r in _stress_runs(key) if r.get("issue_key") == key]
    if run_id == "latest":
        if not runs:
            return f"no stress run kept for {key} — run: python -m tools.run_perf <P> ... --profile stress"
        # the newest stress run per endpoint
        latest = {}
        for r in runs:
            for b in r.get("budgets") or []:
                latest[b["endpoint"]] = (r, b)
        picks = list(latest.values())
    else:
        picks = [(r, b) for r in runs if r["id"] == run_id for b in r.get("budgets") or []]
        if not picks:
            return f"{run_id} is not a stress run of {key} (python -m tools.perf_baseline {key} lists them)"
    out = []
    for r, b in picks:
        cap = b.get("capacity_rps")
        if not cap:
            out.append(f"  ✗ {b['endpoint']}: {r['id']} found no capacity (the budget broke at the first step) — not approved")
            continue
        row = pp.approve(key, b["endpoint"], cap, r["id"], by, note)
        out.append(f"  ✓ {b['endpoint']}: baseline {row['rps']} req/s (from {r['id']}, {r['ts']})")
    return f"{key}:\n" + "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scope", nargs="?", default="")
    ap.add_argument("--approve", default="", help="a stress run id, or 'latest'")
    ap.add_argument("--by", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    scope = a.scope.strip().upper()
    if a.approve:
        if "-" not in scope:
            print("--approve needs a card key (ONODE-76)")
            return 2
        by = a.by or getpass.getuser()
        print(approve(scope, a.approve.strip(), by, a.note))
        return 0
    print(show(scope))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
