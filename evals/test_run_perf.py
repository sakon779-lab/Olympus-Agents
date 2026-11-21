# -*- coding: utf-8 -*-
"""The performance regression (tools/run_perf, 21 Nov 2026): every card's k6 script on QA main,
re-measured — what Jenkins's Olympus-<P>-Perf job runs. No k6 here (test_perf_budget runs the real
one); the measurement is stubbed, the JUnit, the exit codes and the script check are real.
"""
import os
import sys
import tempfile
import xml.etree.ElementTree as ET

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"
import tools.run_perf as rp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


qa = tempfile.mkdtemp(prefix="qa_perf_")
perf = os.path.join(qa, "tests", "node_demo", "perf")
os.makedirs(perf)
for k in ("ONODE-76", "ONODE-90"):
    open(os.path.join(perf, f"{k}.k6.js"), "w").write("export default function () {}")
open(os.path.join(perf, "OTHER-1.k6.js"), "w").write("")       # another project's script is not ours

HELD = ("ONODE-76 · POST /passes/quote · p(95)<300", True, "measured 1.6 ms")
CROSSED = ("ONODE-90 · GET /passes/{id} · p(95)<500", False, "measured 812 ms")
NOTHING = ("ONODE-90 · GET /passes/{id} · rate<0.01", False, "measured NOTHING — 0 requests")
seen = []


def fake(cases_by_key, errors=None):
    def _m(key, script, source):
        seen.append((key, source))
        return {"key": key, "script": script, "cases": cases_by_key.get(key, []),
                "error": (errors or {}).get(key)}
    return _m


_orig = rp.measure
try:
    print("== 1. every card's script of THIS project is measured, tagged with the run ==")
    rp.measure = fake({"ONODE-76": [HELD], "ONODE-90": [HELD]})
    junit = os.path.join(qa, "results", "perf", "junit.xml")
    rc = rp.main(["ONODE", "--qa-dir", qa, "--service", "node_demo", "--junit", junit, "--source", "jenkins-perf-7"])
    check("both ONODE scripts, not OTHER-1, each with the Jenkins build as its source",
          sorted(seen) == [("ONODE-76", "jenkins-perf-7"), ("ONODE-90", "jenkins-perf-7")], seen)
    check("every budget held → exit 0", rc == 0, rc)
    suite = ET.parse(junit).getroot()
    check("the JUnit suite is perf.ONODE with one case per threshold, none failed",
          suite.get("name") == "perf.ONODE" and suite.get("tests") == "2" and suite.get("failures") == "0",
          ET.tostring(suite)[:300])

    print("\n== 2. a crossed budget — or one that measured nothing — is a red test ==")
    rp.measure = fake({"ONODE-76": [HELD], "ONODE-90": [CROSSED, NOTHING]})
    rc = rp.main(["ONODE", "--qa-dir", qa, "--service", "node_demo", "--junit", junit])
    suite = ET.parse(junit).getroot()
    fails = [c for c in suite.iter("testcase") if c.find("failure") is not None]
    check("exit 3 (Jenkins: UNSTABLE) and both ONODE-90 cases failed with the measured value",
          rc == 3 and len(fails) == 2 and "812 ms" in fails[0].find("failure").get("message")
          and "NOTHING" in fails[1].find("failure").get("message"), (rc, ET.tostring(suite)[:400]))

    print("\n== 3. a script that could not be measured is an error, never a pass ==")
    rp.measure = fake({"ONODE-76": [HELD]}, errors={"ONODE-90": "ONODE-90: the script does not carry the "
                                                                "contract's budgets — not run"})
    rc = rp.main(["ONODE", "--qa-dir", qa, "--service", "node_demo", "--junit", junit])
    suite = ET.parse(junit).getroot()
    check("exit 2 and the JUnit carries an <error> for ONODE-90",
          rc == 2 and suite.get("errors") == "1" and "budgets" in ET.tostring(suite, encoding="unicode"), rc)
    rc = rp.main(["NOPE", "--qa-dir", qa, "--service", "node_demo"])
    check("a project with no script at all → exit 2, not a green build", rc == 2, rc)
finally:
    rp.measure = _orig

print("\n== 4. measure() holds a script to its contract before running it ==")
import core.tools.apollo_client as ac  # noqa: E402
_gc = ac.get_design_contract
ac.get_design_contract = lambda key: {"endpoints": [{"method": "POST", "path": "/passes/quote"}],
                                      "performance": [{"endpoint": "POST /passes/quote", "vus": 10,
                                                       "duration": "30s", "p95_ms": 300, "max_error_rate": 0.01}]}
try:
    loose = os.path.join(perf, "ONODE-91.k6.js")
    open(loose, "w").write("// thresholds: 'http_req_duration{name:post_passes_quote}': ['p(95)<900']")
    r = rp.measure("ONODE-91", loose, "t")
    check("a loosened threshold → not run, named", r["error"] and "not run" in r["error"] and "p(95)<300" in r["error"], r)
    ac.get_design_contract = lambda key: {}
    r = rp.measure("ONODE-91", loose, "t")
    check("a card whose contract has no budget → an error, never measured against nothing",
          r["error"] and "no performance budget" in r["error"], r)
finally:
    ac.get_design_contract = _gc

print("\n== 5. the job is declared where jobs are (QA repo) and runs on the host ==")
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "run_perf.py"),
           encoding="utf-8").read()
check("run_perf takes the same exclusive lock and the same ledger as Artemis's run_k6",
      'envs.exclusive("perf")' in src and "pr.record(" in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
