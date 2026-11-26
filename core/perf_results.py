# -*- coding: utf-8 -*-
"""Every k6 run is kept — the measured numbers, not only the verdict (19 Nov 2026).

`run_k6` used to hand its result back as text in one tool answer: k6's summary.json lived in a temp
folder, nothing reached Postgres or the KB, so nobody could say whether an endpoint's p95 moved
between cards. Functional results go to TestRun nodes every round; performance had no ledger.

One run = one record, in three places (the same layout as security findings):
  * `logs/perf/runs.jsonl`                     — the file of record, append-only
  * Postgres `perf_runs` (one row per budget)  — what a Grafana panel reads
  * Neo4j `(:PerfRun)-[:MEASURED]->(:Ticket)`  — what Apollo answers from

Per budget: endpoint, VUs, duration, the budget (p95_ms, max_error_rate), the measured p95 / avg /
max / error rate / request count, and whether each threshold held. Plus the card, the target, the
app commit that was deployed, and the script.

    python -m core.perf_results [KEY|PROJECT]     # the runs, newest last, per endpoint

The Postgres and graph copies are best-effort and loud; the jsonl line is always written first.
"""
import json
import os
import subprocess
import uuid
from typing import Dict, List, Optional


def _path() -> str:
    # anchored to the Olympus checkout, never the caller's cwd: a run started from another folder (a
    # Jenkins workspace, a worktree) wrote a second ledger nobody read (21 Nov 2026)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.getenv("PERF_RESULTS_DIR") or os.path.join(root, "logs", "perf")
    return os.path.join(d, "runs.jsonl")


def _tag(endpoint: str) -> str:
    from core.perf_budget import _tag as t
    return t(endpoint)


def per_budget(budgets: List[Dict], res: Dict) -> List[Dict]:
    """One row per budget: the budget and what k6 measured for that endpoint's tagged requests."""
    metrics = res.get("metrics") or {}
    th = res.get("thresholds") or {}
    rows = []
    for b in budgets or []:
        t = _tag(b["endpoint"])
        dur = metrics.get(f"http_req_duration{{name:{t}}}") or {}
        failed = metrics.get(f"http_req_failed{{name:{t}}}") or {}
        reqs = metrics.get(f"http_reqs{{name:{t}}}") or {}
        held = {**(th.get(f"http_req_duration{{name:{t}}}") or {}), **(th.get(f"http_req_failed{{name:{t}}}") or {})}
        rows.append({
            "endpoint": b["endpoint"], "vus": b.get("vus"), "duration": b.get("duration"),
            "p95_budget_ms": b.get("p95_ms"), "max_error_rate": b.get("max_error_rate"),
            "p95_ms": dur.get("p(95)"), "avg_ms": dur.get("avg"), "max_ms": dur.get("max"),
            "error_rate": failed.get("value", failed.get("rate")),
            # http_reqs{name:…} is exported only when a threshold names it; the failure RATE always
            # carries its passes + fails, which is every request of that endpoint
            "requests": reqs.get("count") if reqs.get("count") is not None else (
                int(failed.get("passes", 0) + failed.get("fails", 0)) if ("passes" in failed or "fails" in failed)
                else None),
        })
        n = rows[-1]["requests"]
        try:
            from core.perf_profiles import seconds
            secs = seconds(b.get("duration") or "30s")
        except ValueError:
            secs = 0
        # throughput: closed-loop VUs send fewer requests when the app slows, so the p95 can hold while
        # the req/s falls — jenkins-perf-1 quoted at 6,432 req/s against 9,070 the day before (26 Nov 2026)
        rows[-1]["rps"] = round(n / secs, 1) if n and secs else None
        # a threshold over NO samples passes in k6 — ONODE-76's second run sent 0 GETs (its setup made
        # no pass) and "held" its GET budget (21 Nov 2026). A budget that measured nothing is not held.
        rows[-1]["measured_nothing"] = not n
        rows[-1]["held"] = bool(held) and all(held.values()) and bool(n)
    return rows


def unmeasured(rec: Dict) -> List[str]:
    """The endpoints of a kept run whose budget saw no request at all."""
    return [b["endpoint"] for b in rec.get("budgets") or [] if b.get("measured_nothing")]


def app_commit(key: str) -> str:
    """The commit the deployer's clone stands on = the code the perf stack runs ('' when unknown)."""
    try:
        from core.config import settings
        ws = settings.workspace_for("Hermes", key)
        r = subprocess.run(["git", "-C", ws, "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def record(key: str, script: str, target: str, budgets: List[Dict], res: Dict,
           commit: Optional[str] = None, source: str = "artemis") -> Dict:
    """Keep one k6 run. Returns the record (with its id). `source` says who ran it: "artemis" (the
    card's own round) or the CI run that re-measured every script (`jenkins-perf-<build>`)."""
    key = str(key or "").upper()
    # the offset rides along: a naive local time went into TIMESTAMPTZ as UTC, 7 h in the future on a
    # Bangkok machine (21 Nov 2026) — every Grafana panel would have drawn the run in the wrong place
    from datetime import datetime
    rec = {"id": f"perf-{uuid.uuid4().hex[:10]}", "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
           "source": str(source or "artemis"),
           "issue_key": key, "project": key.split("-")[0] if key else "", "target": target,
           "script": os.path.basename(str(script or "")), "commit": app_commit(key) if commit is None else commit,
           "rc": res.get("rc"), "budgets": per_budget(budgets, res),
           "thresholds": res.get("thresholds") or {}}
    # the run is ok when k6 says so AND every budget saw requests (a threshold over none "passes")
    rec["ok"] = bool(res.get("ok")) and not unmeasured(rec)
    return _keep(rec)


def record_profile(key: str, script: str, target: str, budget: Dict, profile: str, result: Dict,
                   verdict: Dict, baseline_rps=None, source: str = "manual", commit: Optional[str] = None) -> Dict:
    """Keep one load-profile run (core.perf_profiles) of one endpoint: the phase it is judged on, the
    rate it ran at, the capacity a stress search found, the verdict and every phase/step behind it."""
    key = str(key or "").upper()
    from datetime import datetime
    judged = {"load": "load", "endurance": "late", "spike": "after"}.get(profile)
    phases = result.get("phases") or {}
    if profile == "stress":
        held = [s for s in result.get("steps") or [] if s.get("held")]
        row = max(held, key=lambda s: s["rate"]) if held else {}
    else:
        row = phases.get(judged) or {}
    b = {"endpoint": budget["endpoint"], "vus": None, "duration": f"{row.get('seconds')}s" if row else None,
         "p95_budget_ms": budget.get("p95_ms"), "max_error_rate": budget.get("max_error_rate"),
         "p95_ms": row.get("p95_ms"), "avg_ms": row.get("avg_ms"), "max_ms": row.get("max_ms"),
         "error_rate": row.get("error_rate"), "requests": row.get("requests"), "rps": row.get("rps"),
         "rate_rps": row.get("rate"), "capacity_rps": result.get("capacity_rps"), "baseline_rps": baseline_rps,
         "target_rps": budget.get("target_rps"), "status": verdict.get("status"), "why": verdict.get("why"),
         "held": verdict.get("status") == "passed", "measured_nothing": not row.get("requests"),
         "drift": result.get("drift"), "phases": phases or None, "steps": result.get("steps")}
    rec = {"id": f"perf-{uuid.uuid4().hex[:10]}", "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
           "source": str(source or "manual"), "profile": profile, "issue_key": key,
           "project": key.split("-")[0] if key else "", "target": target, "script": os.path.basename(str(script or "")),
           "commit": app_commit(key) if commit is None else commit, "rc": result.get("rc"), "budgets": [b],
           "thresholds": {}, "ok": b["held"]}
    return _keep(rec)


def _keep(rec: Dict) -> Dict:
    try:
        p = _path()
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"⚠️ perf run {rec['id']}: could not write {_path()}: {e}")
    if os.getenv("PERF_RESULTS_STORES", "1") != "0":
        _to_postgres(rec)
        _to_graph(rec)
    return rec


_PG_DDL = """CREATE TABLE IF NOT EXISTS perf_runs (
    run_id VARCHAR, endpoint VARCHAR, issue_key VARCHAR, project VARCHAR, ran_at TIMESTAMPTZ,
    target VARCHAR, commit VARCHAR, vus INTEGER, duration VARCHAR, p95_budget_ms DOUBLE PRECISION,
    max_error_rate DOUBLE PRECISION, p95_ms DOUBLE PRECISION, avg_ms DOUBLE PRECISION,
    max_ms DOUBLE PRECISION, error_rate DOUBLE PRECISION, requests BIGINT, held BOOLEAN, run_ok BOOLEAN,
    source VARCHAR, PRIMARY KEY (run_id, endpoint))"""
# the table predates `source` (21 Nov 2026): CREATE IF NOT EXISTS never adds a column to it
_PG_MIGRATE = ("ALTER TABLE perf_runs ADD COLUMN IF NOT EXISTS source VARCHAR, "
               "ADD COLUMN IF NOT EXISTS profile VARCHAR, ADD COLUMN IF NOT EXISTS rps DOUBLE PRECISION, "
               "ADD COLUMN IF NOT EXISTS rate_rps DOUBLE PRECISION, ADD COLUMN IF NOT EXISTS capacity_rps DOUBLE PRECISION, "
               "ADD COLUMN IF NOT EXISTS baseline_rps DOUBLE PRECISION, ADD COLUMN IF NOT EXISTS status VARCHAR")


def _to_postgres(rec: Dict) -> None:
    try:
        from sqlalchemy import create_engine, text
        from core.config import settings
        eng = create_engine(settings.DATABASE_URI)
        with eng.begin() as c:
            c.execute(text(_PG_DDL))
            c.execute(text(_PG_MIGRATE))
            for b in rec["budgets"]:
                c.execute(text("""INSERT INTO perf_runs (run_id, endpoint, issue_key, project, ran_at, target,
                        commit, vus, duration, p95_budget_ms, max_error_rate, p95_ms, avg_ms, max_ms, error_rate,
                        requests, held, run_ok, source, profile, rps, rate_rps, capacity_rps, baseline_rps, status)
                    VALUES (:id, :ep, :k, :p, :ts, :tg, :c, :vus, :dur, :bud, :mer, :p95, :avg, :mx, :er, :n, :held, :ok,
                            :src, :prof, :rps, :rate, :cap, :base, :st)
                    ON CONFLICT (run_id, endpoint) DO NOTHING"""),
                          {"id": rec["id"], "ep": b["endpoint"], "k": rec["issue_key"], "p": rec["project"],
                           "ts": rec["ts"], "tg": rec["target"], "c": rec["commit"], "vus": b.get("vus"),
                           "dur": b.get("duration"), "bud": b.get("p95_budget_ms"), "mer": b.get("max_error_rate"),
                           "p95": b.get("p95_ms"), "avg": b.get("avg_ms"), "mx": b.get("max_ms"),
                           "er": b.get("error_rate"), "n": b.get("requests"), "held": b.get("held"),
                           "ok": rec["ok"], "src": rec.get("source"), "prof": rec.get("profile") or "budget",
                           "rps": b.get("rps"), "rate": b.get("rate_rps"), "cap": b.get("capacity_rps"),
                           "base": b.get("baseline_rps"), "st": b.get("status") or ("passed" if b.get("held") else "failed")})
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ perf run {rec['id']}: Postgres copy failed: {str(e)[:160]}")


def _to_graph(rec: Dict) -> None:
    try:
        from core.tools.neo4j_ops import get_neo4j_driver
        d = get_neo4j_driver()
        try:
            with d.session() as s:
                s.run("""MERGE (r:PerfRun {id: $id})
                         SET r.ran_at = $ts, r.ok = $ok, r.target = $target, r.commit = $commit,
                             r.script = $script, r.issue_key = $key, r.budgets = $budgets, r.source = $source,
                             r.profile = $profile
                         WITH r OPTIONAL MATCH (t:Ticket {id: $key})
                         FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (r)-[:MEASURED]->(t))""",
                      id=rec["id"], ts=rec["ts"], ok=rec["ok"], target=rec["target"], commit=rec["commit"],
                      script=rec["script"], key=rec["issue_key"], source=rec.get("source"), profile=rec.get("profile") or "budget",
                      budgets=json.dumps(rec["budgets"], ensure_ascii=False))
        finally:
            d.close()
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ perf run {rec['id']}: graph copy failed: {str(e)[:160]}")


def runs(scope: str = "") -> List[Dict]:
    """Every kept run, oldest first; `scope` = a card key or a project prefix."""
    scope = str(scope or "").upper()
    out = []
    try:
        with open(_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                k = str(r.get("issue_key", ""))
                if not scope or k == scope or k.startswith(scope + "-"):
                    out.append(r)
    except OSError:
        pass
    return out


def _fmt(v, unit=""):
    # a rate (0.01) is not a latency: one decimal place printed the 1% budget as "0.0"
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.1f}{unit}" if abs(v) >= 1 else f"{v:g}{unit}"
    return f"{v}{unit}"


def report(scope: str = "") -> str:
    rows = runs(scope)
    if not rows:
        return f"no k6 run kept{' for ' + scope if scope else ''} ({_path()})"
    by_ep = {}
    for r in rows:
        for b in r.get("budgets") or []:
            by_ep.setdefault(b["endpoint"], []).append((r, b))
    lines = [f"k6 runs kept: {len(rows)}{' for ' + scope if scope else ''}"]
    for ep, items in by_ep.items():
        lines.append(f"\n{ep}")
        for r, b in items:
            prof = r.get("profile") or "budget"
            st = b.get("status") or ("held" if b.get("held") else "CROSSED")
            extra = ""
            if prof == "stress":
                extra = f" · capacity {_fmt(b.get('capacity_rps'))} req/s (baseline {_fmt(b.get('baseline_rps'))})"
            elif prof != "budget":
                extra = f" · at {_fmt(b.get('rate_rps'))} req/s"
            lines.append(f"  {r['ts']}  {r['issue_key']:<10} {r.get('commit') or '?':<9} "
                         f"{str(r.get('source') or 'artemis')[:20]:<20} {prof:<9} "
                         f"{st:<14} p95 {_fmt(b.get('p95_ms'), 'ms')} "
                         f"(budget {_fmt(b.get('p95_budget_ms'), 'ms')}) · errors {_fmt(b.get('error_rate'))} "
                         f"(max {_fmt(b.get('max_error_rate'))}) · {b.get('vus')} VUs {b.get('duration')} · "
                         f"{_fmt(b.get('requests'))} req · {_fmt(b.get('rps'))} req/s{extra}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print(report(sys.argv[1] if len(sys.argv) > 1 else ""))
