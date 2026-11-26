# -*- coding: utf-8 -*-
"""Load profiles: throughput, a capacity a person approves, and load/endurance/spike made from it (26 Nov 2026).

jenkins-perf-1 quoted POST /passes/quote at 6,432 req/s against 9,070 the day before and every budget
held: closed-loop VUs send fewer requests when the app slows, so a p95 budget cannot see throughput
fall. core/perf_profiles runs the card's own scenario OPEN-loop (constant-arrival-rate) and judges
whether the app keeps up. This eval drives real k6 against a throwaway local server whose capacity is
limited on purpose, and the judgement rules through a fake k6.
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp(prefix="perf_profiles_")
os.environ["PERF_RESULTS_DIR"] = TMP          # never the real ledger
os.environ["PERF_RESULTS_STORES"] = "0"       # never the real Postgres / KB

from core import perf_budget as pb  # noqa: E402
from core import perf_profiles as pp  # noqa: E402
from core import perf_results as pr  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


SCRIPT = os.path.join(TMP, "X-1.k6.js")
open(SCRIPT, "w", encoding="utf-8").write("""import http from 'k6/http';
import { fail } from 'k6';
export const options = {
  scenarios: { get_ping: { executor: 'constant-vus', vus: 2, duration: '2s', exec: 'pingScenario' } },
  thresholds: { 'http_req_duration{name:get_ping}': ['p(95)<50'], 'http_req_failed{name:get_ping}': ['rate<0.01'] },
};
export function setup() { return { seeded: 'yes' }; }
export function pingScenario(data) {
  if (!data || data.seeded !== 'yes') { fail('setup data did not arrive'); }
  http.get(`${__ENV.BASE_URL}/ping`, { tags: { name: 'get_ping' } });
}
export function teardown(data) { http.get(`${__ENV.BASE_URL}/teardown`); }
""")
BUDGET = {"endpoint": "GET /ping", "p95_ms": 50, "max_error_rate": 0.01}

print("\n== 1. policy: defaults, the project's override, a typo is loud ==")
check("defaults: load 0.8, endurance 0.5, spike 1.5", (pp.DEFAULTS["load"], pp.DEFAULTS["endurance"],
                                                         pp.DEFAULTS["spike"]) == (0.8, 0.5, 1.5))
import core.roles as roles  # noqa: E402
_dp = roles.declared_project
try:
    roles.declared_project = lambda k: {"perf": {"load": 0.7, "load_duration": "2m"}}
    pol = pp.policy("X-1")
    check("a project's perf policy wins key by key", pol["load"] == 0.7 and pol["load_duration"] == "2m"
          and pol["spike"] == 1.5, pol)
    roles.declared_project = lambda k: {"perf": {"laod": 0.7}}
    try:
        pp.policy("X-1")
        check("an unknown policy key is refused", False)
    except ValueError as e:
        check("an unknown policy key is refused, naming the real keys", "laod" in str(e) and "load" in str(e))
    roles.declared_project = lambda k: {"perf": {"load": "high"}}
    try:
        pp.policy("X-1")
        check("a non-number is refused", False)
    except ValueError:
        check("a non-number is refused", True)
finally:
    roles.declared_project = _dp

print("\n== 2. the script says WHAT a request is; the profile says HOW HARD ==")
check("a scenario named by the budget's tag can be driven", pp.scenario_problems(open(SCRIPT).read(), BUDGET) == [])
check("no scenario named by the tag → named problem",
      "get_ping" in " ".join(pp.scenario_problems("export const options = {scenarios: {x: {}}}", BUDGET)))
w = pp.wrapper(SCRIPT, BUDGET, [{"name": "a", "rate": 10, "seconds": 2}], max_vus=20)
check("the wrapper imports the card's script and runs its scenario's exec at a fixed rate",
      "file:///" in w and "sc.exec" in w and '"constant-arrival-rate"' in w and '"rate": 10' in w, w[:400])
check("…passes setup and teardown through (only those the script exports)",
      "card.setup()" in w and "card.teardown(data)" in w)
check("…judges each phase on its own (tagged thresholds, dropped iterations per phase)",
      "http_req_duration{name:get_ping,phase:a}" in w and "dropped_iterations{scenario:p_a}" in w)
open(os.path.join(TMP, "noset.k6.js"), "w").write("export const options = {scenarios: {get_ping: {exec: 'f'}}};\n"
                                                    "export function f() {}\n")
check("a script with no setup() gets none (k6 would call an undefined one)",
      "setup" not in pp.wrapper(os.path.join(TMP, "noset.k6.js"), BUDGET, [{"name": "a", "rate": 1, "seconds": 1}], 5))

print("\n== 3. real k6, a server whose capacity is limited on purpose ==")
GATE = threading.Lock()
WORK = [0.0]
TORN = []


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/teardown":
            TORN.append(1)
        with GATE:                    # one request at a time: capacity ≈ 1 / WORK req/s
            time.sleep(WORK[0])
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"
have_k6 = os.path.exists(pb.K6_BIN)
if not have_k6:
    print(f"  SKIP real-k6 sections: no k6 at {pb.K6_BIN}")
else:
    r = pp.run_phases(SCRIPT, BASE, BUDGET, [{"name": "slow", "rate": 20, "seconds": 3},
                                             {"name": "fast", "rate": 60, "seconds": 3}], max_vus=20)
    ph = r["phases"]
    check("k6 completed, the card's setup() data reached its exec, teardown ran",
          r["rc"] == 0 and TORN, (r["rc"], r["output"][-400:]))
    check("each phase is measured on its own, at its own rate (throughput = what was sent)",
          55 <= ph["slow"]["requests"] <= 66 and 170 <= ph["fast"]["requests"] <= 190
          and abs(ph["fast"]["rps"] - 60) < 5, {n: (p["requests"], p["rps"]) for n, p in ph.items()})
    check("…both held (p95 under budget, nothing dropped)", ph["slow"]["held"] and ph["fast"]["held"], ph)

    WORK[0] = 0.008                   # ≈ 125 req/s at most
    said = []
    pol = dict(pp.DEFAULTS, stress_step="4s", stress_start_rps=25, stress_max_rps=1000, max_vus=30)
    res = pp.stress(SCRIPT, BASE, BUDGET, pol, say=said.append)
    check("stress finds the capacity: the rate rises until the budget breaks, then is bisected",
          res.get("broke_at_rps") and 25 <= res["capacity_rps"] < res["broke_at_rps"] <= 400 and len(res["steps"]) >= 4,
          {k: res.get(k) for k in ("capacity_rps", "broke_at_rps")})
    check("…the capacity sits near what the server can do (≈125 req/s), not at tonight's start rate",
          50 <= res["capacity_rps"] <= 160, res.get("capacity_rps"))
    check("…every step says its rate, p95, what was sent and dropped", said and "req/s" in said[0] and "dropped" in said[0])
    WORK[0] = 0.0

print("\n== 4. the judgement, through a fake k6 ==")


def fake(numbers):
    """A k6 stand-in: per phase name → (p95, error_rate, share of the scheduled requests sent, dropped)."""
    def run(wrapper_path, base, timeout_s=0, mock_url=None):
        text = open(wrapper_path, encoding="utf-8").read()
        opts = json.loads(re.search(r"export const options = (\{.*\});", text, re.S).group(1))
        m = {}
        for sc_name, sc in opts["scenarios"].items():
            name = sc_name[2:]
            p95, er, share, dropped = numbers.get(name, (5.0, 0.0, 1.0, 0))
            n = int(sc["rate"] * int(sc["duration"][:-1]) * share)
            sel = f"name:get_ping,phase:{name}"
            m[f"http_req_duration{{{sel}}}"] = {"p(95)": p95, "avg": p95 / 2, "max": p95 * 2}
            m[f"http_req_failed{{{sel}}}"] = {"value": er}
            m[f"http_reqs{{{sel}}}"] = {"count": n}
            m[f"dropped_iterations{{scenario:{sc_name}}}"] = {"count": dropped}
        return {"rc": 0, "metrics": m, "output": ""}
    return run


pol = dict(pp.DEFAULTS, load_duration="60s", endurance_duration="90s", recover_s=10, spike_hold="20s")
r = pp.load(SCRIPT, BASE, BUDGET, pol, 1000, runner=fake({"load": (12.0, 0.0, 1.0, 0)}))
check("load runs at 80% of the APPROVED baseline and holds within budget",
      r["held"] and r["phases"]["load"]["rate"] == 800, r["phases"]["load"])
r = pp.load(SCRIPT, BASE, BUDGET, pol, 1000, runner=fake({"load": (12.0, 0.0, 0.8, 9000)}))
check("…the app not keeping up (iterations dropped, 80% of the rate sent) fails it — p95 alone looked fine",
      not r["held"] and "dropped" in r["why"], r["why"])
r = pp.endurance(SCRIPT, BASE, BUDGET, pol, 1000,
                 runner=fake({"early": (8.0, 0, 1, 0), "middle": (14.0, 0, 1, 0), "late": (30.0, 0, 1, 0)}))
check("endurance: inside budget in every window, but p95 drifted 3.75× → failed, named as accumulation",
      not r["held"] and r["drift"] == 3.75 and "drifted" in r["why"] and r["phases"]["late"]["rate"] == 500, r.get("why"))
r = pp.endurance(SCRIPT, BASE, BUDGET, pol, 1000,
                 runner=fake({"early": (1.2, 0, 1, 0), "late": (3.0, 0, 1, 0)}))
check("…a 2.5× drift of a couple of milliseconds is noise, not a leak (drift_min_ms)", r["held"], r.get("why"))
r = pp.spike(SCRIPT, BASE, BUDGET, pol, 1000,
             runner=fake({"spike": (400.0, 0.2, 0.6, 5000), "after": (9.0, 0, 1, 0)}))
check("spike: overflowing DURING the spike is allowed; judged on recovery after it",
      r["held"] and not r["phases"]["spike"]["held"] and r["phases"]["spike"]["rate"] == 1500, r.get("why"))
r = pp.spike(SCRIPT, BASE, BUDGET, pol, 1000,
             runner=fake({"spike": (400.0, 0.2, 0.6, 5000), "after": (90.0, 0.05, 1, 0)}))
check("…not back within budget recover_s after it → failed, saying so", not r["held"] and "recover" in r["why"], r["why"])

slept = []
r = pp.stress(SCRIPT, BASE, BUDGET, dict(pol, stress_start_rps=100, stress_max_rps=1000),
              runner=fake({"step": (5.0, 0, 1, 0)}), say=lambda *_: None, sleep=slept.append)
check("stress with nothing breaking never pauses, and says it reached the ceiling",
      slept == [] and r["capacity_rps"] == 800 and r["ceiling"], r)
calls = []


def _breaks_above_300(wrapper_path, base, timeout_s=0, mock_url=None):
    rate = json.loads(re.search(r"export const options = (\{.*\});", open(wrapper_path).read(), re.S)
                      .group(1))["scenarios"]["p_step"]["rate"]
    calls.append(rate)
    return fake({"step": (5.0, 0, 1, 0) if rate <= 300 else (900.0, 0, 0.7, 500)})(wrapper_path, base)


r = pp.stress(SCRIPT, BASE, BUDGET, dict(pol, stress_start_rps=100, stress_cooldown_s=30),
              runner=_breaks_above_300, say=lambda *_: None, sleep=slept.append)
check("after a step that BROKE, the next step waits stress_cooldown_s (the first live run read a "
      "draining backlog as two more breaks)", slept == [30] and calls == [100, 200, 400, 300, 350]
      and r["capacity_rps"] == 300, (slept, calls, r.get("capacity_rps")))

stress_res = {"capacity_rps": 700, "broke_at_rps": 800, "steps": [{"rate": 700, "held": True, "requests": 14000,
                                                                     "p95_ms": 20.0, "seconds": 20, "rps": 700.0}]}
v = pp.judge_stress(stress_res, BUDGET, None, pol)
check("stress with no approved baseline → needs-approval, saying how", v["status"] == "needs-approval"
      and "--approve" in v["why"], v)
check("…within stress_drop of the baseline → passed", pp.judge_stress(stress_res, BUDGET, 800, pol)["status"] == "passed")
v = pp.judge_stress(stress_res, BUDGET, 1000, pol)
check("…30% below the baseline (allowed 20%) → failed, a capacity regression", v["status"] == "failed" and "30%" in v["why"], v)
v = pp.judge_stress(stress_res, dict(BUDGET, target_rps=600), 700, pol)
check("…a load level (capacity × 0.8 = 560) below the card's target_rps 600 → failed", v["status"] == "failed"
      and "target_rps" in v["why"], v)

print("\n== 5. the baseline is a person's, and load/endurance/spike follow it ==")
rec = pr.record_profile("X-1", SCRIPT, BASE, BUDGET, "stress", stress_res,
                        pp.judge_stress(stress_res, BUDGET, None, pol), source="test")
check("a stress run is kept with its capacity, status and steps", rec["profile"] == "stress"
      and rec["budgets"][0]["capacity_rps"] == 700 and rec["budgets"][0]["status"] == "needs-approval"
      and rec["budgets"][0]["rps"] == 700.0)
from tools import perf_baseline as tb  # noqa: E402
check("no baseline until a person approves one", pp.baseline_rps("X-1", "GET /ping") is None)
out = tb.approve("X-1", rec["id"], "tester")
check("perf_baseline --approve <run> writes the capacity as the baseline", pp.baseline_rps("X-1", "GET /ping") == 700
      and "700" in out, out)
check("…and the listing shows it with who approved it", "tester" in tb.show("X-1") and rec["id"] in tb.show("X-1"))

print("\n== 6. run_perf --profile: one JUnit case per endpoint per profile ==")
from tools import run_perf as rp  # noqa: E402
check("nightly = budget, stress, load · weekly = endurance, spike",
      rp.profiles_of("nightly") == ["budget", "stress", "load"] and rp.profiles_of("weekly") == ["endurance", "spike"])
import core.tools.apollo_client as ac  # noqa: E402
import core.environments as envs  # noqa: E402
from contextlib import contextmanager  # noqa: E402
saved = (ac.get_design_contract, rp._target, pp.stress, pp.load, envs.exclusive, pp.baseline_rps)


@contextmanager
def _free(kind, wait_s=0):
    yield envs.Hold(True)


try:
    ac.get_design_contract = lambda k: {"performance": [{"endpoint": "GET /ping", "vus": 2, "duration": "2s",
                                                         "p95_ms": 50, "max_error_rate": 0.01}]}
    rp._target = lambda k: (BASE, None)
    envs.exclusive = _free
    pp.stress = lambda *a, **k: dict(stress_res)
    pp.load = lambda *a, **k: {"profile": "load", "rc": 0, "held": False, "why": "p95 80 ms ≥ budget 50 ms",
                               "phases": {"load": {"rate": 560, "seconds": 60, "requests": 33600, "p95_ms": 80.0}}}
    pp.baseline_rps = lambda k, e: None
    r1 = rp.measure_profiles("X-2", SCRIPT, "test", ["stress", "load"], say=lambda *_: None)
    st = {n.split(" · ")[-1]: s for n, s, _ in r1["cases"]}
    check("no baseline: stress needs approval (with the run id to approve), load is skipped",
          st == {"stress": "needs-approval", "load": "skipped"} and "--approve perf-" in r1["cases"][0][2], r1["cases"])
    pp.baseline_rps = lambda k, e: 700.0
    r2 = rp.measure_profiles("X-2", SCRIPT, "test", ["stress", "load"], say=lambda *_: None)
    st = {n.split(" · ")[-1]: s for n, s, _ in r2["cases"]}
    check("with a baseline: stress passes, load runs and fails with its reason",
          st == {"stress": "passed", "load": "failed"} and "p95 80" in r2["cases"][1][2], r2["cases"])
    xml = rp.junit("X", [r1, r2])
    check("JUnit: a skipped case is <skipped/>, needs-approval is a failure that says so",
          "<skipped" in xml and "needs approval:" in xml and 'failures="2"' in xml, xml)
finally:
    ac.get_design_contract, rp._target, pp.stress, pp.load, envs.exclusive, pp.baseline_rps = saved

print("\n== 7. throughput on every budget run, and target_rps in the contract ==")
rows = pr.per_budget([{"endpoint": "GET /ping", "vus": 10, "duration": "30s", "p95_ms": 50, "max_error_rate": 0.01}],
                     {"metrics": {"http_reqs{name:get_ping}": {"count": 27449}}})
check("a budget run's row carries req/s (requests ÷ duration)", rows[0]["rps"] == 915.0, rows[0])
ok = {"endpoints": [{"method": "GET", "path": "/ping"}],
      "performance": [{"endpoint": "GET /ping", "p95_ms": 50, "target_rps": 200}]}
check("target_rps is optional and accepted when positive", pb.validate(ok) == [], pb.validate(ok))
bad = {"endpoints": [{"method": "GET", "path": "/ping"}],
       "performance": [{"endpoint": "GET /ping", "p95_ms": 50, "target_rps": "lots"}]}
check("…refused when it is not a number", any("target_rps" in e for e in pb.validate(bad)))
check("Artemis's brief says the scenario is NAMED by the tag and runs through exec",
      "NAMED by the budget's tag" in pb.brief({"performance": [BUDGET]}, "X-1", "svc"))

srv.shutdown()
print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
