# -*- coding: utf-8 -*-
"""Performance budgets: contract → Artemis's brief → k6 script fidelity → a REAL k6 run → the gate.

Runs k6 for real against a throwaway local HTTP server (two short scenarios, ~2 s). Skipped with a
note when k6 is not installed (K6_BIN), never faked.
"""
import http.server
import os
import socketserver
import sys
import tempfile
import threading

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"
from core import perf_budget as pb  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


CONTRACT = {"endpoints": [{"method": "GET", "path": "/passes/{id}"}, {"method": "POST", "path": "/passes"}],
            "performance": [{"endpoint": "POST /passes", "vus": 2, "duration": "2s",
                             "p95_ms": 5000, "max_error_rate": 0.01}]}

print("== 1. Prometheus's save-time check ==")
check("a well-formed budget passes", pb.validate(CONTRACT) == [])
bad = {"endpoints": CONTRACT["endpoints"],
       "performance": [{"endpoint": "POST /refunds", "vus": 5000, "p95_ms": -1, "duration": "soon",
                        "max_error_rate": 2}]}
errs = pb.validate(bad)
check("an endpoint the card does not deliver, 5000 VUs, a negative p95, a bad duration and rate "
      "are each named", len(errs) == 5, errs)
check("no performance section → nothing to check, no brief",
      pb.validate({}) == [] and pb.brief({}, "X-1", "svc") == "")

print("\n== 2. Artemis's brief and the script fidelity check ==")
b = pb.brief(CONTRACT, "X-1", "node_demo")
check("the brief names the script path and the exact thresholds",
      "tests/node_demo/perf/X-1.k6.js" in b and "p(95)<5000" in b and "rate<0.01" in b, b[:200])
GOOD = """import http from 'k6/http';
export const options = {
  scenarios: { post_passes: { executor: 'constant-vus', vus: 2, duration: '2s' } },
  thresholds: {
    'http_req_duration{name:post_passes}': ['p(95)<5000'],
    'http_req_failed{name:post_passes}': ['rate<0.01'],
  },
};
export default function () {
  http.post(`${__ENV.BASE_URL}/passes`, '{}', { tags: { name: 'post_passes' } });
}
"""
check("the faithful script carries every budget", pb.script_problems(GOOD, CONTRACT) == [])
LOOSE = GOOD.replace("p(95)<5000", "p(95)<9000")
check("a loosened threshold is caught", any("p(95)<5000" in p for p in pb.script_problems(LOOSE, CONTRACT)))

print("\n== 3. a REAL k6 run decides ==")
if not os.path.isfile(pb.K6_BIN):
    print(f"  SKIP k6 not installed at {pb.K6_BIN} — the run checks did not execute")
else:
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(201)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    d = tempfile.mkdtemp()
    good_p, tight_p = os.path.join(d, "good.k6.js"), os.path.join(d, "tight.k6.js")
    open(good_p, "w", encoding="utf-8").write(GOOD)
    open(tight_p, "w", encoding="utf-8").write(GOOD.replace("p(95)<5000", "p(95)<0.001"))
    r = pb.run(good_p, base, 120)
    check("a budget the server meets → k6 PASSED (exit 0, every threshold ok)",
          r["ok"] and r["rc"] == 0 and r["thresholds"], r)
    good_run = r
    r = pb.run(tight_p, base, 120)
    check("a budget it cannot meet → k6 FAILED (exit 99), the crossed threshold named",
          not r["ok"] and r["rc"] == 99
          and r["thresholds"].get("http_req_duration{name:post_passes}", {}).get("p(95)<0.001") is False, r)
    srv.shutdown()

    print("\n== 3b. every run is KEPT, with the numbers (19 Nov 2026) ==")
    os.environ["PERF_RESULTS_DIR"] = tempfile.mkdtemp(prefix="perf_eval_")
    os.environ["PERF_RESULTS_STORES"] = "0"           # no Postgres / graph writes from an eval
    import core.perf_results as pr
    rec = pr.record("ZZP-1", good_p, base, pb.budgets(CONTRACT), good_run, commit="abc1234")
    b = rec["budgets"][0] if rec["budgets"] else {}
    check("the record carries the endpoint's measured p95, error rate and request count",
          b.get("endpoint") == "POST /passes" and isinstance(b.get("p95_ms"), (int, float))
          and b.get("error_rate") == 0 and (b.get("requests") or 0) > 0 and b.get("held") is True, rec)
    pr.record("ZZP-1", tight_p, base, pb.budgets(CONTRACT), r, commit="abc1234")
    kept = pr.runs("ZZP")
    check("…both runs are in logs/perf/runs.jsonl, the crossed one as not held",
          len(kept) == 2 and kept[0]["ok"] and not kept[1]["ok"], kept)
    rep = pr.report("ZZP")
    check("…and the report lists them per endpoint", "POST /passes" in rep and "CROSSED" in rep and "held" in rep, rep)
    print("\n== 3c. a budget that measured NOTHING is not held (ONODE-76, 21 Nov 2026) ==")
    srv2 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    base2 = f"http://127.0.0.1:{srv2.server_address[1]}"
    empty_p = os.path.join(d, "empty.k6.js")
    # the threshold is there, the tagged request never goes out — ONODE-76's GET scenario after a setup
    # that seeded nothing
    open(empty_p, "w", encoding="utf-8").write(GOOD.replace(
        "http.post(`${__ENV.BASE_URL}/passes`, '{}', { tags: { name: 'post_passes' } });", "return;"))
    r0 = pb.run(empty_p, base2, 120)
    srv2.shutdown()
    check("k6 itself calls a threshold over zero samples passed (why the platform must not trust it)",
          r0["rc"] == 0, r0)
    rec0 = pr.record("ZZP-2", empty_p, base2, pb.budgets(CONTRACT), r0, commit="abc1234")
    b0 = rec0["budgets"][0]
    check("…the kept record says measured_nothing, not held, and the run is not ok",
          b0.get("measured_nothing") is True and b0.get("held") is False and rec0["ok"] is False, rec0)
    check("…and unmeasured() names the endpoint", pr.unmeasured(rec0) == ["POST /passes"], pr.unmeasured(rec0))
    src_a = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "artemis",
                              "agent.py"), encoding="utf-8").read()
    check("run_k6 records every run it makes", "pr.record(key, full, base, pb.budgets(contract), res)" in src_a)

print("\n== 4. the publish gate (completion.perf_budget) ==")
import core.guard_hooks as gh  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
from core.agent_context import set_issue_key  # noqa: E402
from core.guard_runtime import Block, GuardCtx  # noqa: E402
orig = ac.get_design_contract
ac.get_design_contract = lambda key: CONTRACT
set_issue_key("X-1")
try:
    st = {}
    blk = gh.perf_budget_before(GuardCtx("Artemis", "create_pr", {"title": "x"}, "playwright", st, {}))
    check("no passing k6 run → create_pr BLOCKED", isinstance(blk, Block) and "k6" in blk.message, blk)
    gh.perf_budget_after(GuardCtx("Artemis", "run_k6", {"script_path": "s"}, "playwright", st, {},
                                  {"success": True, "output": "⚡ k6 PASSED — every budget held"}))
    check("after a passing run → publishing goes through",
          gh.perf_budget_before(GuardCtx("Artemis", "git_push", {}, "playwright", st, {})) is None)
    gh.perf_budget_after(GuardCtx("Artemis", "write_file", {"file_path": "tests/x/perf/X-1.k6.js"},
                                  "playwright", st, {}, {"success": True}))
    check("rewriting the k6 script → unverified again, blocked",
          isinstance(gh.perf_budget_before(GuardCtx("Artemis", "git_push", {}, "playwright", st, {})), Block))
    ac.get_design_contract = lambda key: {"endpoints": CONTRACT["endpoints"]}
    check("a card with no budgets is never held by this gate",
          gh.perf_budget_before(GuardCtx("Artemis", "git_push", {}, "playwright", {}, {})) is None)
finally:
    ac.get_design_contract = orig
    set_issue_key(None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
