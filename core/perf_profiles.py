# -*- coding: utf-8 -*-
"""Load profiles over a card's k6 script — throughput, capacity, and how the app behaves at it (26 Nov 2026).

A card's budget run (`perf_budget`) holds N VUs firing back to back for 30 s and checks the p95. That
run cannot see throughput fall: when the app slows down, closed-loop VUs simply send fewer requests,
and the p95 still looks fine. `jenkins-perf-1` measured POST /passes/quote at 6,432 req/s against
9,070 the day before (−29%) and every budget "held".

So the run here is OPEN-loop — k6's `constant-arrival-rate`: the RATE is fixed, and what is measured
is whether the app keeps up (p95 and errors within the card's budget, no iteration dropped because
every VU was still waiting). Five profiles, one engine:

  stress     — the rate is stepped up (×2, then bisected) until the budget breaks; the last rate that
               held is the endpoint's CAPACITY. A measurement, not a pass/fail — it is judged against
               the BASELINE a person approved (`tools/perf_baseline`): more than `stress_drop` below it
               is a capacity regression. No approved baseline = needs-approval.
  load       — `load` × baseline (0.8) for `load_duration`: the budget must hold.
  endurance  — `endurance` × baseline (0.5) for `endurance_duration`, in three windows: the budget must
               hold in each, and the last window's p95 must not have drifted from the first (a leak,
               a pool that does not give back) by more than `endurance_drift`×.
  spike      — `spike` × baseline (1.5) for `spike_hold`; the spike itself may overflow. Judged on
               RECOVERY: after `recover_s` back at the endurance rate, the budget holds again.

The baseline, never tonight's own stress, is what load/endurance/spike are computed from: 80% of a
capacity that halved tonight is a load test that passes on a regression.

Who does what: Artemis's script says WHAT a request is (one scenario per budget, named by the budget's
tag, its `exec` function, its seed in `setup()`); this module says HOW HARD — it writes a small wrapper
that imports the script, takes the scenario's `exec`, `setup` and `teardown`, and replaces the load
shape. The card's own thresholds are not used here; each phase gets the budget's thresholds tagged by
phase, so every phase is measured on its own.

Policy (`.olympus/project.json` "perf", per app in a monorepo; every key optional):
    {"load": 0.8, "endurance": 0.5, "spike": 1.5, "stress_drop": 0.2, "endurance_drift": 1.5,
     "load_duration": "5m", "endurance_duration": "30m", "spike_hold": "30s", "recover_s": 30,
     "stress_step": "20s", "stress_start_rps": 50, "stress_max_rps": 20000, "max_vus": 300}
A contract's budget may carry `"target_rps"` — the traffic the business expects; a capacity whose
load level is below it is a finding.

Limit stated: k6 and the app share this laptop's CPU, so a capacity is the MACHINE's, not production's.
It is for trends and regressions, never a promise of req/s in production.
"""
import json
import math
import os
import re
import tempfile
import time
from typing import Dict, List, Optional

PROFILES = ("stress", "load", "endurance", "spike")
DEFAULTS = {"load": 0.8, "endurance": 0.5, "spike": 1.5, "stress_drop": 0.2, "endurance_drift": 1.5,
            "drift_min_ms": 10, "load_duration": "5m", "endurance_duration": "30m", "spike_hold": "30s",
            "recover_s": 30, "stress_step": "20s", "stress_start_rps": 50, "stress_max_rps": 20000,
            "stress_refine": 2, "stress_cooldown_s": 30, "max_vus": 300, "max_dropped": 0.01, "min_achieved": 0.95}


def seconds(d) -> int:
    """'30s' / '5m' / '1h' / 30 → seconds."""
    if isinstance(d, (int, float)) and not isinstance(d, bool):
        return int(d)
    m = re.fullmatch(r"\s*(\d+)\s*(ms|s|m|h)?\s*", str(d or ""))
    if not m:
        raise ValueError(f"not a duration: {d!r}")
    n, u = int(m.group(1)), m.group(2) or "s"
    return {"ms": max(1, n // 1000), "s": n, "m": n * 60, "h": n * 3600}[u]


def policy(key: str = "") -> Dict:
    """The project's `perf` policy over the defaults. An unknown key or a wrong type is loud."""
    out = dict(DEFAULTS)
    declared = {}
    if key:
        try:
            from core.roles import declared_project
            declared = (declared_project(key) or {}).get("perf") or {}
        except Exception:  # noqa: BLE001 — no manifest = the defaults
            declared = {}
    if not isinstance(declared, dict):
        raise ValueError(f"{key}: .olympus/project.json `perf` must be an object")
    for k, v in declared.items():
        if k not in DEFAULTS:
            raise ValueError(f"{key}: .olympus/project.json perf.{k} is not a perf policy key "
                             f"({', '.join(sorted(DEFAULTS))})")
        if isinstance(DEFAULTS[k], str):
            seconds(v)
        elif not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
            raise ValueError(f"{key}: perf.{k} must be a positive number (got {v!r})")
        out[k] = v
    return out


# ── the wrapper ────────────────────────────────────────────────────────────────────────────────────
def _exports(text: str) -> set:
    return set(re.findall(r"export\s+(?:async\s+)?(?:function\s*\*?\s*|const\s+|let\s+|var\s+)([A-Za-z_$][\w$]*)", text))


def scenario_problems(script_text: str, budget: Dict) -> List[str]:
    """Can a profile drive this budget's endpoint? It needs a scenario named by the budget's tag."""
    from core.perf_budget import _tag
    t = _tag(budget["endpoint"])
    if not re.search(rf"['\"]?\b{re.escape(t)}\b['\"]?\s*:\s*\{{", script_text):
        return [f"{budget['endpoint']}: no scenario named '{t}' in options.scenarios — a load profile "
                f"drives the scenario named by the budget's tag (its exec function is the request)"]
    return []


def wrapper(script_path: str, budget: Dict, phases: List[Dict], max_vus: int) -> str:
    """The k6 module that runs `phases` (each {name, rate, seconds}) of the budget's scenario."""
    from core.perf_budget import _tag
    t = _tag(budget["endpoint"])
    text = open(script_path, encoding="utf-8").read()
    ex = _exports(text)
    url = "file:///" + os.path.abspath(script_path).replace("\\", "/").lstrip("/")
    p95 = budget["p95_ms"]
    scen, th, start = {}, {}, 0
    for ph in phases:
        rate = max(1, int(round(ph["rate"])))
        pre = int(min(max_vus, max(5, math.ceil(rate * max(p95, 50) / 1000.0 * 2))))
        scen[f"p_{ph['name']}"] = {
            "executor": "constant-arrival-rate", "rate": rate, "timeUnit": "1s",
            "duration": f"{int(ph['seconds'])}s", "preAllocatedVUs": pre, "maxVUs": int(max_vus),
            "exec": "__olympus_exec", "startTime": f"{start}s", "tags": {"phase": ph["name"]},
            "gracefulStop": "5s"}
        sel = f"name:{t},phase:{ph['name']}"
        th[f"http_req_duration{{{sel}}}"] = [f"p(95)<{p95}"]
        th[f"http_req_failed{{{sel}}}"] = [f"rate<{budget.get('max_error_rate', 0.01)}"]
        th[f"http_reqs{{{sel}}}"] = ["count>=0"]
        th[f"dropped_iterations{{scenario:p_{ph['name']}}}"] = ["count>=0"]
        start += int(ph["seconds"]) + 5
    lines = [f"import * as card from {json.dumps(url)};",
             f"const sc = ((card.options || {{}}).scenarios || {{}})[{json.dumps(t)}];",
             f"if (!sc) {{ throw new Error('no scenario named {t} in the card script'); }}",
             "const run = card[sc.exec || 'default'];",
             "export function __olympus_exec(data) { return run(data); }"]
    if "setup" in ex:
        lines.append("export function setup() { return card.setup(); }")
    if "teardown" in ex:
        lines.append("export function teardown(data) { return card.teardown(data); }")
    lines.append("export const options = " + json.dumps(
        {"scenarios": scen, "thresholds": th, "summaryTrendStats": ["avg", "min", "med", "max", "p(90)", "p(95)"],
         "discardResponseBodies": False}, indent=1) + ";")
    return "\n".join(lines) + "\n"


def run_phases(script_path: str, base: str, budget: Dict, phases: List[Dict], mock_url: Optional[str] = None,
               max_vus: int = 300, runner=None) -> Dict:
    """Run the phases once; {"rc", "output", "phases": {name: {rate, p95_ms, error_rate, requests,
    rps, dropped, held}}}. `runner` = the k6 call (an eval passes a fake)."""
    from core import perf_budget as pb
    d = tempfile.mkdtemp(prefix="k6prof_")
    w = os.path.join(d, "profile.js")
    with open(w, "w", encoding="utf-8") as f:
        f.write(wrapper(script_path, budget, phases, max_vus))
    total = sum(int(p["seconds"]) + 5 for p in phases) + 120
    res = (runner or pb.run)(w, base, timeout_s=total + 300, mock_url=mock_url)
    m = res.get("metrics") or {}
    t = pb._tag(budget["endpoint"])
    out = {}
    for ph in phases:
        sel = f"name:{t},phase:{ph['name']}"
        dur = m.get(f"http_req_duration{{{sel}}}") or {}
        failed = m.get(f"http_req_failed{{{sel}}}") or {}
        reqs = m.get(f"http_reqs{{{sel}}}") or {}
        dropped = (m.get(f"dropped_iterations{{scenario:p_{ph['name']}}}") or {}).get("count") or 0
        n = reqs.get("count")
        if n is None and ("passes" in failed or "fails" in failed):
            n = int(failed.get("passes", 0) + failed.get("fails", 0))
        n = int(n or 0)
        rate = max(1, int(round(ph["rate"])))
        expected = rate * int(ph["seconds"])
        row = {"rate": rate, "seconds": int(ph["seconds"]), "p95_ms": dur.get("p(95)"), "avg_ms": dur.get("avg"),
               "max_ms": dur.get("max"), "error_rate": failed.get("value", failed.get("rate")), "requests": n,
               "rps": round(n / ph["seconds"], 1) if ph["seconds"] else None, "dropped": int(dropped),
               "achieved": round(n / expected, 3) if expected else None}
        out[ph["name"]] = dict(row, held=_holds(row, budget))
    return {"rc": res.get("rc"), "output": res.get("output", ""), "phases": out}


def _holds(row: Dict, budget: Dict, pol: Optional[Dict] = None) -> bool:
    """A phase held: requests were sent, p95 and errors within the budget, and the app kept up with the
    rate (nothing dropped for want of a free VU, nearly every scheduled request sent)."""
    pol = pol or DEFAULTS
    if not row.get("requests") or row.get("p95_ms") is None:
        return False
    if row["p95_ms"] >= budget["p95_ms"]:
        return False
    if (row.get("error_rate") or 0) >= budget.get("max_error_rate", 0.01):
        return False
    expected = row["rate"] * row["seconds"]
    if expected and row.get("dropped", 0) / expected > pol["max_dropped"]:
        return False
    return (row.get("achieved") or 0) >= pol["min_achieved"]


# ── the profiles ───────────────────────────────────────────────────────────────────────────────────
def stress(script, base, budget, pol, mock_url=None, runner=None, say=print, sleep=time.sleep) -> Dict:
    """Step the rate up until the budget breaks; capacity = the highest rate that held.

    After a step that BROKE, the next one waits `stress_cooldown_s`: the first live run (26 Nov 2026)
    bisected GET /passes/{id} straight after an 800 req/s overload and read 600 and 500 as broken
    (p95 ~750 ms) — the app was still draining the backlog; fresh, both held."""
    step = seconds(pol["stress_step"])
    rate, good, bad, steps = float(pol["stress_start_rps"]), 0, None, []

    def one(r):
        if steps and not steps[-1]["held"]:
            sleep(pol["stress_cooldown_s"])
        ph = run_phases(script, base, budget, [{"name": "step", "rate": r, "seconds": step}], mock_url,
                        int(pol["max_vus"]), runner)
        row = ph["phases"]["step"]
        row["held"] = _holds(row, budget, pol)
        steps.append(row)
        say(f"    {int(r):>6} req/s → p95 {_n(row['p95_ms'])} ms · errors {_n(row['error_rate'])} · "
            f"sent {_n(row['rps'])}/s · dropped {row['dropped']} → {'held' if row['held'] else 'BROKE'}")
        return row["held"], ph

    while rate <= pol["stress_max_rps"]:
        ok, ph = one(rate)
        if ph["rc"] not in (0, 99):
            return {"profile": "stress", "error": f"k6 did not complete (exit {ph['rc']}): {ph['output'][-800:]}",
                    "steps": steps}
        if not ok:
            bad = rate
            break
        good = rate
        rate *= 2
    for _ in range(int(pol["stress_refine"]) if bad and good else 0):
        mid = (good + bad) / 2
        if bad - good < max(5, good * 0.05):
            break
        ok, _ph = one(mid)
        good, bad = (mid, bad) if ok else (good, mid)
    return {"profile": "stress", "capacity_rps": int(good), "broke_at_rps": int(bad) if bad else None,
            "ceiling": bad is None, "steps": steps}


def load(script, base, budget, pol, baseline_rps, mock_url=None, runner=None) -> Dict:
    r = baseline_rps * pol["load"]
    ph = run_phases(script, base, budget, [{"name": "load", "rate": r, "seconds": seconds(pol["load_duration"])}],
                    mock_url, int(pol["max_vus"]), runner)
    row = ph["phases"]["load"]
    row["held"] = _holds(row, budget, pol)
    return {"profile": "load", "rc": ph["rc"], "output": ph["output"], "phases": ph["phases"], "held": row["held"],
            "why": "" if row["held"] else _why(row, budget)}


def endurance(script, base, budget, pol, baseline_rps, mock_url=None, runner=None) -> Dict:
    r = baseline_rps * pol["endurance"]
    w = max(10, seconds(pol["endurance_duration"]) // 3)
    phs = [{"name": n, "rate": r, "seconds": w} for n in ("early", "middle", "late")]
    ph = run_phases(script, base, budget, phs, mock_url, int(pol["max_vus"]), runner)
    rows = ph["phases"]
    why = []
    for n in ("early", "middle", "late"):
        rows[n]["held"] = _holds(rows[n], budget, pol)
        if not rows[n]["held"]:
            why.append(f"{n}: {_why(rows[n], budget)}")
    a, z = rows["early"].get("p95_ms"), rows["late"].get("p95_ms")
    drift = round(z / a, 2) if a and z else None
    if drift and drift > pol["endurance_drift"] and (z - a) > pol["drift_min_ms"]:
        why.append(f"p95 drifted {drift}× from the first window ({_n(a)} ms) to the last ({_n(z)} ms) — "
                   f"something accumulates (a leak, a pool that does not give back)")
    return {"profile": "endurance", "rc": ph["rc"], "output": ph["output"], "phases": rows, "drift": drift,
            "held": not why, "why": "; ".join(why)}


def spike(script, base, budget, pol, baseline_rps, mock_url=None, runner=None) -> Dict:
    calm = baseline_rps * pol["endurance"]
    phs = [{"name": "before", "rate": calm, "seconds": 30},
           {"name": "spike", "rate": baseline_rps * pol["spike"], "seconds": seconds(pol["spike_hold"])},
           {"name": "settle", "rate": calm, "seconds": int(pol["recover_s"])},
           {"name": "after", "rate": calm, "seconds": 30}]
    ph = run_phases(script, base, budget, phs, mock_url, int(pol["max_vus"]), runner)
    rows = ph["phases"]
    for n in rows:
        rows[n]["held"] = _holds(rows[n], budget, pol)
    held = rows["after"]["held"]
    return {"profile": "spike", "rc": ph["rc"], "output": ph["output"], "phases": rows, "held": held,
            "why": "" if held else f"did not recover within {pol['recover_s']}s of the spike: "
                                   f"{_why(rows['after'], budget)}"}


def _why(row: Dict, budget: Dict) -> str:
    if not row.get("requests"):
        return "sent no request"
    out = []
    if row.get("p95_ms") is not None and row["p95_ms"] >= budget["p95_ms"]:
        out.append(f"p95 {_n(row['p95_ms'])} ms ≥ budget {budget['p95_ms']} ms")
    if (row.get("error_rate") or 0) >= budget.get("max_error_rate", 0.01):
        out.append(f"errors {_n(row['error_rate'])} ≥ {budget.get('max_error_rate', 0.01)}")
    if row.get("dropped"):
        out.append(f"{row['dropped']} iterations dropped (no free VU — the app did not keep up)")
    if (row.get("achieved") or 0) < DEFAULTS["min_achieved"]:
        out.append(f"sent {_n(row.get('rps'))}/s of {row['rate']}/s scheduled")
    return ", ".join(out) or "not held"


def _n(v):
    if v is None:
        return "—"
    return f"{v:.1f}" if isinstance(v, float) and abs(v) >= 1 else (f"{v:g}" if isinstance(v, float) else str(v))


# ── baselines: the capacity a PERSON approved ─────────────────────────────────────────────────────
def _baselines_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.getenv("PERF_RESULTS_DIR") or os.path.join(root, "logs", "perf")
    return os.path.join(d, "baselines.jsonl")


def baselines(key: str = "") -> Dict[tuple, Dict]:
    """(KEY, endpoint) → the latest approved baseline row."""
    out = {}
    try:
        with open(_baselines_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not key or r.get("issue_key") == key.upper():
                    out[(r["issue_key"], r["endpoint"])] = r
    except OSError:
        pass
    return out


def baseline_rps(key: str, endpoint: str) -> Optional[float]:
    r = baselines(key).get((key.upper(), endpoint))
    return float(r["rps"]) if r and r.get("rps") else None


def approve(key: str, endpoint: str, rps: float, run_id: str, by: str, note: str = "") -> Dict:
    """Write a baseline. Only a person's command calls this (tools/perf_baseline) — never an agent and
    never a scheduled run: a baseline that moves itself down with every regression measures nothing."""
    from datetime import datetime
    row = {"issue_key": key.upper(), "endpoint": endpoint, "rps": int(rps), "run_id": run_id, "approved_by": by,
           "ts": datetime.now().astimezone().isoformat(timespec="seconds"), "note": note}
    p = _baselines_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def judge_stress(result: Dict, budget: Dict, baseline: Optional[float], pol: Dict) -> Dict:
    """{"status": passed|failed|needs-approval, "why"} for a stress result."""
    cap = result.get("capacity_rps") or 0
    if result.get("error"):
        return {"status": "error", "why": result["error"]}
    tgt = budget.get("target_rps")
    if tgt and cap * pol["load"] < tgt:
        return {"status": "failed", "why": f"capacity {cap} req/s × load {pol['load']} = {int(cap * pol['load'])} "
                                           f"req/s is below the {tgt} req/s the card expects (target_rps)"}
    if not cap:
        return {"status": "failed", "why": f"the budget broke at the first step ({pol['stress_start_rps']} req/s)"}
    if baseline is None:
        return {"status": "needs-approval",
                "why": f"capacity {cap} req/s measured; no approved baseline yet — a person approves one "
                       f"(python -m tools.perf_baseline <KEY> --approve <run id>), load/endurance/spike follow it"}
    floor = baseline * (1 - pol["stress_drop"])
    if cap < floor:
        return {"status": "failed", "why": f"capacity {cap} req/s is {int(100 - cap * 100 / baseline)}% below the "
                                           f"approved baseline {int(baseline)} req/s (allowed {int(pol['stress_drop'] * 100)}%)"}
    return {"status": "passed", "why": f"capacity {cap} req/s (baseline {int(baseline)}, floor {int(floor)})"
                                       + (" — the search reached stress_max_rps without breaking" if result.get("ceiling") else "")}
