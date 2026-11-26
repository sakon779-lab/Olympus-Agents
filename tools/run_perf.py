# -*- coding: utf-8 -*-
"""The performance regression: every card's k6 script on QA main, re-measured (21 Nov 2026).

Artemis runs a card's k6 script once, in that card's round. Nothing ran it again: a later card that
made POST /passes/quote fifty times slower, and declared no budget of its own, was never measured.
The functional suite has its nightly regression (Olympus-<P>-Regression); this is the perf twin.

    python -m tools.run_perf <PROJECT> --qa-dir <QA repo checkout> --service <folder>
                             [--junit results/perf/junit.xml] [--source jenkins-perf-12]

For every `tests/<service>/perf/<KEY>.k6.js`: the card's contract budgets (the same check Artemis's
run_k6 makes — a script that no longer carries every budget verbatim is a failure, never run), the
project's PERF stack (`environments.perf`, else `deploy.url`), the machine-wide exclusive lock (no
functional gate or red team runs during a measurement), and the same ledger (`core.perf_results`:
logs/perf/runs.jsonl, Postgres perf_runs, KB PerfRun), tagged with `--source`.

`--profile` (26 Nov 2026, core/perf_profiles) adds open-loop load shapes over the same script:
`stress` (capacity, judged against the baseline a person approved), `load`, `endurance`, `spike`
(computed from that baseline). `nightly` = budget,stress,load · `weekly` = endurance,spike. One test
case per endpoint per profile; a stress with no approved baseline is needs-approval (a failed case
that says how to approve), and load/endurance/spike without one are skipped.

JUnit: one test case per budget threshold (`ONODE-76 · POST /passes/quote · p95<300`), failed when k6
says it was crossed, with the measured value in the message — so Jenkins shows a crossed budget as a
red test. Exit 0 = every budget held · 3 = a budget crossed (Jenkins: UNSTABLE) · 2 = could not
measure (no script, no target, k6 missing, lock not had).
"""
import argparse
import glob
import os
import sys
from typing import Dict, List
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _target(key: str):
    """(base_url, mock_url) — the same resolution as Artemis's run_k6."""
    from core import environments as envs
    from core.roles import declared_project
    perf = envs.env_for(key, "perf")
    deploy = (declared_project(key) or {}).get("deploy") or {}
    deploy = deploy if isinstance(deploy, dict) else {}
    return ((perf or {}).get("url") or deploy.get("url"),
            (perf or {}).get("mock_url") or deploy.get("mock_url"))


def measure(key: str, script: str, source: str) -> Dict:
    """One card's script: {key, script, cases: [(name, ok, message)], error}."""
    from core import perf_budget as pb
    from core import perf_results as pr
    from core.tools.apollo_client import get_design_contract
    out = {"key": key, "script": script, "cases": [], "error": None}
    contract = get_design_contract(key) or {}
    budgets = pb.budgets(contract)
    if not budgets:
        out["error"] = f"{key}: no performance budget in its contract — nothing to hold the script to"
        return out
    problems = pb.script_problems(open(script, encoding="utf-8").read(), contract)
    if problems:
        out["error"] = f"{key}: the script does not carry the contract's budgets — not run:\n  " + "\n  ".join(problems)
        return out
    base, mock = _target(key)
    if not base:
        out["error"] = f"{key}: the project declares no environments.perf and no deploy.url"
        return out
    from core import environments as envs
    with envs.exclusive("perf") as held:
        if not held:
            out["error"] = f"{key}: {held.why} — not measured"
            return out
        res = pb.run(script, base, mock_url=mock)
    if res.get("rc") not in (0, 99):
        out["error"] = f"{key}: k6 did not complete (exit {res.get('rc')}):\n{str(res.get('output'))[-1500:]}"
    rec = pr.record(key, script, base, budgets, res, source=source)
    measured = {b["endpoint"]: b for b in rec["budgets"]}
    for b in budgets:
        m = measured.get(b["endpoint"]) or {}
        t = pb._tag(b["endpoint"])
        th = res.get("thresholds") or {}
        for metric, expr, value, unit in (
                (f"http_req_duration{{name:{t}}}", f"p(95)<{b['p95_ms']}", m.get("p95_ms"), " ms"),
                (f"http_req_failed{{name:{t}}}", f"rate<{b['max_error_rate']}", m.get("error_rate"), "")):
            ok = (th.get(metric) or {}).get(expr)
            if m.get("measured_nothing"):
                ok = False            # a threshold over no samples "passes" in k6; it measured nothing
            name = f"{key} · {b['endpoint']} · {expr}"
            msg = (f"measured {value}{unit} at {b['vus']} VUs for {b['duration']} "
                   f"({m.get('requests')} requests) against {base} · kept as {rec['id']}")
            if m.get("measured_nothing"):
                msg = "measured NOTHING — 0 requests carried this endpoint's tag (its scenario never sent one) · " + msg
            out["cases"].append((name, ok is True, msg if ok is not None else "k6 reported no verdict for it — " + msg))
    return out


ALIASES = {"nightly": ["budget", "stress", "load"], "weekly": ["endurance", "spike"],
           "all": ["budget", "stress", "load", "endurance", "spike"]}


def profiles_of(arg: str) -> List[str]:
    from core.perf_profiles import PROFILES
    out = []
    for p in [x.strip().lower() for x in str(arg or "budget").split(",") if x.strip()]:
        for q in ALIASES.get(p, [p]):
            if q != "budget" and q not in PROFILES:
                raise SystemExit(f"unknown profile {q!r} (budget, stress, load, endurance, spike, nightly, weekly, all)")
            if q not in out:
                out.append(q)
    return out


def measure_profiles(key: str, script: str, source: str, profiles: List[str], say=print) -> Dict:
    """The load profiles of one card's script: {key, script, cases: [(name, status, message)], error}.
    status = passed | failed | needs-approval | skipped | error."""
    from core import perf_budget as pb
    from core import perf_profiles as pp
    from core import perf_results as pr
    from core.tools.apollo_client import get_design_contract
    out = {"key": key, "script": script, "cases": [], "error": None}
    contract = get_design_contract(key) or {}
    budgets = pb.budgets(contract)
    raw = {str(r.get("endpoint", "")).strip(): r for r in contract.get("performance") or [] if isinstance(r, dict)}
    if not budgets:
        out["error"] = f"{key}: no performance budget in its contract — nothing to hold the script to"
        return out
    text = open(script, encoding="utf-8").read()
    problems = pb.script_problems(text, contract) + [p for b in budgets for p in pp.scenario_problems(text, b)]
    if problems:
        out["error"] = f"{key}: the script cannot be driven by a load profile — not run:\n  " + "\n  ".join(problems)
        return out
    base, mock = _target(key)
    if not base:
        out["error"] = f"{key}: the project declares no environments.perf and no deploy.url"
        return out
    pol = pp.policy(key)
    from core import environments as envs
    for b in budgets:
        b = dict(b, target_rps=raw.get(b["endpoint"], {}).get("target_rps"))
        base_rps = pp.baseline_rps(key, b["endpoint"])
        for prof in profiles:
            name = f"{key} · {b['endpoint']} · {prof}"
            if prof != "stress" and not base_rps:
                out["cases"].append((name, "skipped", f"no approved capacity baseline for {b['endpoint']} — "
                                                      f"{prof} is computed from it (run stress, then "
                                                      f"python -m tools.perf_baseline {key} --approve <run id>)"))
                continue
            say(f"  ⏱ {name}" + (f" (baseline {int(base_rps)} req/s)" if base_rps else ""))
            with envs.exclusive("perf", wait_s=3600) as held:
                if not held:
                    out["cases"].append((name, "error", f"{held.why} — not measured"))
                    continue
                if prof == "stress":
                    res = pp.stress(script, base, b, pol, mock_url=mock, say=say)
                else:
                    res = getattr(pp, prof)(script, base, b, pol, base_rps, mock_url=mock)
            if prof == "stress":
                verdict = pp.judge_stress(res, b, base_rps, pol)
            elif res.get("rc") not in (0, 99):
                verdict = {"status": "error", "why": f"k6 did not complete (exit {res.get('rc')}): "
                                                     f"{str(res.get('output'))[-800:]}"}
            else:
                verdict = {"status": "passed" if res.get("held") else "failed",
                           "why": res.get("why") or _phase_line(res)}
            rec = pr.record_profile(key, script, base, b, prof, res, verdict, baseline_rps=base_rps, source=source)
            msg = f"{verdict['why']} · kept as {rec['id']}"
            if prof == "stress" and verdict["status"] == "needs-approval":
                msg = msg.replace("--approve <run id>", f"--approve {rec['id']}")
            out["cases"].append((name, verdict["status"], msg))
    return out


def _phase_line(res: Dict) -> str:
    return " · ".join(f"{n} {r.get('rate')}/s p95 {r.get('p95_ms') and round(r['p95_ms'], 1)} ms "
                      f"errors {r.get('error_rate')}" for n, r in (res.get("phases") or {}).items())


def _st(ok) -> str:
    return ok if isinstance(ok, str) else ("passed" if ok else "failed")


def junit(project: str, results: List[Dict]) -> str:
    cases, failures, errors = [], 0, 0
    for r in results:
        cls = quoteattr(f"perf.{r['key']}")
        if r["error"]:
            errors += 1
            cases.append(f'  <testcase classname={cls} name={quoteattr(r["key"] + " · k6 run")}>'
                         f'<error message={quoteattr(r["error"].splitlines()[0][:300])}>{escape(r["error"])}</error>'
                         f'</testcase>')
        for name, ok, msg in r["cases"]:
            st = _st(ok)
            if st == "passed":
                cases.append(f'  <testcase classname={cls} name={quoteattr(name)}><system-out>{escape(msg)}'
                             f'</system-out></testcase>')
            elif st == "skipped":
                cases.append(f'  <testcase classname={cls} name={quoteattr(name)}>'
                             f'<skipped message={quoteattr(msg[:300])}/></testcase>')
            elif st == "error":
                errors += 1
                cases.append(f'  <testcase classname={cls} name={quoteattr(name)}>'
                             f'<error message={quoteattr(msg[:300])}>{escape(msg)}</error></testcase>')
            else:
                failures += 1
                cases.append(f'  <testcase classname={cls} name={quoteattr(name)}>'
                             f'<failure message={quoteattr(("needs approval: " if st == "needs-approval" else "budget crossed: ") + msg[:250])}>{escape(msg)}</failure>'
                             f'</testcase>')
    n = len(cases)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name={quoteattr("perf." + project)} '
            f'tests="{n}" failures="{failures}" errors="{errors}">\n' + "\n".join(cases) + "\n</testsuite>\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project")
    ap.add_argument("--qa-dir", required=True, help="a checkout of the QA repo (its main)")
    ap.add_argument("--service", required=True, help="the project's folder under tests/")
    ap.add_argument("--junit", default="")
    ap.add_argument("--source", default="manual")
    ap.add_argument("--profile", default="budget",
                    help="budget (default) · stress · load · endurance · spike · nightly · weekly · all (comma list)")
    a = ap.parse_args(argv)
    project = a.project.strip().upper()
    profiles = profiles_of(a.profile)
    scripts = sorted(glob.glob(os.path.join(a.qa_dir, "tests", a.service, "perf", "*.k6.js")))
    scripts = [s for s in scripts if os.path.basename(s).upper().startswith(project + "-")]
    results = []
    for s in scripts:
        key = os.path.basename(s)[: -len(".k6.js")].upper()
        print(f"⚡ {key}: {os.path.relpath(s, a.qa_dir)}", flush=True)
        try:
            r = {"key": key, "script": s, "cases": [], "error": None}
            if "budget" in profiles:
                r = measure(key, s, a.source)
            rest = [p for p in profiles if p != "budget"]
            if rest and not r["error"]:
                more = measure_profiles(key, s, a.source, rest)
                r["cases"] += more["cases"]
                r["error"] = more["error"]
        except Exception as e:  # noqa: BLE001 — one card's problem is that card's error, never the run's
            r = {"key": key, "script": s, "cases": [], "error": f"{key}: {type(e).__name__}: {e}"}
        for name, ok, msg in r["cases"]:
            icon = {"passed": "✅ held   ", "skipped": "⏭️ skipped", "error": "⚠️ error  ",
                    "needs-approval": "🟡 needs approval"}.get(_st(ok), "❌ CROSSED")
            print(f"  {icon} {name} — {msg}", flush=True)
        if r["error"]:
            print(f"  ⚠️ {r['error']}", flush=True)
        results.append(r)
    if a.junit:
        os.makedirs(os.path.dirname(os.path.abspath(a.junit)), exist_ok=True)
        with open(a.junit, "w", encoding="utf-8") as f:
            f.write(junit(project, results))
    if not scripts:
        print(f"no k6 script for {project} under tests/{a.service}/perf/ — nothing measured")
        return 2
    crossed = any(_st(ok) in ("failed", "needs-approval") for r in results for _, ok, _ in r["cases"])
    broken = any(r["error"] for r in results) or any(_st(ok) == "error" for r in results for _, ok, _ in r["cases"])
    print(f"\n{len(scripts)} script(s): {'not every case passed (a budget crossed, or a capacity needs approval)' if crossed else 'every budget held' if not broken else 'not all measured'}")
    return 2 if broken and not crossed else (3 if crossed or broken else 0)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Artemis"     # the perf stack is QA's; read the project as QA does
    import core.network_fix  # noqa: F401
    sys.exit(main())
