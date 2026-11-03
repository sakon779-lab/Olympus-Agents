# -*- coding: utf-8 -*-
"""The regression of record runs on whatever CI the project declares — or on Olympus (3 Nov 2026).

Robot suites ended on a Jenkins job, Playwright got one the same day; a team on GitHub Actions or
with no CI must get the same three things — a re-run with no agent, a readable report, verdicts
in the KB — so Jenkins is an adapter, not the design.

  1. ci_for: the project's declaration; nothing declared = kind none; an unknown kind is loud
  2. run_regression dispatches: jenkins → queue the named job · github-actions → gh workflow run
     · none → run the gates locally
  3. JUnit XML — the report every stack and CI writes — parses to the same rows
  4. _ingest: a Playwright run's JUnit twin is not stored a second time; stale reports are skipped
  5. github-actions collect: the newest finished run's artifacts are pulled and ingested

No network, no CI, no KB. Run: python evals/test_ci_regression.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.ci as ci  # noqa: E402
import core.roles as roles  # noqa: E402

DECL = {}
orig_decl = roles.declared_project
roles.declared_project = lambda key: DECL.get(key.split("-")[0], {})

print("== 1. the declaration ==")
DECL["ONODE"] = {"ci": {"kind": "jenkins", "regression": "Olympus-ONODE-Regression"}}
check("jenkins is read from project.json", ci.ci_for("ONODE-8")["kind"] == "jenkins")
check("nothing declared → kind none (Olympus runs it)", ci.ci_for("ZZ-1")["kind"] == "none")
DECL["BAD"] = {"ci": {"kind": "travis"}}
try:
    ci.ci_for("BAD-1")
    check("an unknown kind is refused", False)
except ValueError as e:
    check("an unknown kind is refused, naming the known ones", "github-actions" in str(e), e)

print("\n== 2. dispatch ==")
import tools.trigger_jenkins as tj  # noqa: E402

queued = []
orig_queue = tj.queue
tj.queue = lambda job, token=None: queued.append((job, token)) or 201
try:
    out = ci.run_regression("ONODE-8")
finally:
    tj.queue = orig_queue
check("jenkins → the declared job is queued", queued == [("Olympus-ONODE-Regression", None)], queued)
check("...and the report says who pushes the verdicts", "pushes the verdicts" in out, out)

calls = []
orig_run = ci._run
ci._run = lambda cmd, **k: calls.append(cmd) or ""
DECL["GHA"] = {"ci": {"kind": "github-actions", "regression": "regression.yml"}}
try:
    out = ci.run_regression("GHA-3")
finally:
    ci._run = orig_run
check("github-actions → gh workflow run <file> on the QA repo",
      calls and calls[0][:4] == ["gh", "workflow", "run", "regression.yml"]
      and "sakon779-lab/qa-automation-repo" in calls[0], calls)

ran = []
orig_local = ci._run_locally
ci._run_locally = lambda key: ran.append(key) or "Repo gates: PASSED"
try:
    ci.run_regression("ZZ-1")
finally:
    ci._run_locally = orig_local
check("none → Olympus runs it locally", ran == ["ZZ-1"])
src = open(os.path.join(ROOT, "core", "ci.py"), encoding="utf-8").read()
local = src.split("def _run_locally", 1)[1].split("\ndef ", 1)[0]
check("...in its OWN clone of the QA repo at origin/main, never an agent's workspace",
      "_Regression" in local and "origin/main" in local and "AGENT_WORKSPACE" not in local)

print("\n== 3. JUnit XML ==")
from tools.sync_test_results import parse_junit_xml  # noqa: E402

JUNIT = """<?xml version="1.0"?>
<testsuites time="2.5">
 <testsuite name="ONODE-8.spec.ts" timestamp="2026-11-03T09:00:00.000Z">
  <testcase name="buy › TC-001 buys" classname="ONODE-8.spec.ts" time="0.3"/>
  <testcase name="buy › TC-002 declined" classname="ONODE-8.spec.ts" time="0.2">
   <failure message="expected 402, got 500">stack</failure></testcase>
  <testcase name="buy › TC-003 later" classname="ONODE-8.spec.ts" time="0"><skipped/></testcase>
 </testsuite>
 <testsuite name="tests.test_checkout">
  <testcase name="test_tc_TC-004_rejects" classname="tests.SCRUM-9.test_checkout" time="0.1">
   <error message="boom"/></testcase>
 </testsuite>
</testsuites>"""
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "r-junit.xml")
    open(p, "w", encoding="utf-8").write(JUNIT)
    rows, meta = parse_junit_xml(p)
by = {r["test_name"]: r for r in rows}
check("pass / failure / skipped / error map to PASS FAIL SKIP FAIL",
      [r["status"] for r in rows] == ["PASS", "FAIL", "SKIP", "FAIL"], [r["status"] for r in rows])
check("the card key comes from the suite (a Playwright file)", by["buy › TC-001 buys"]["tc_uid"] == "ONODE-8::TC-001")
check("...or from the classname (a pytest module)", by["test_tc_TC-004_rejects"]["tc_uid"] == "SCRUM-9::TC-004",
      by["test_tc_TC-004_rejects"])
check("the failure message is kept", by["buy › TC-002 declined"]["error_message"] == "expected 402, got 500")
check("the run's time and start come from the report", meta["duration_s"] == 2.5 and meta["started_at"].year == 2026)

# Maestro's JUnit (measured on the real CLI, 3 Nov 2026): name = classname = the flow's name,
# file = the yaml. "TC-001 settings opens" was taken for the CARD key "TC-001".
MAESTRO = """<testsuites><testsuite name="Test Suite" device="olympus_pixel" tests="2" time="22">
  <testcase name="ONODE-12 TC-001 buys a pass" classname="ONODE-12 TC-001 buys a pass" file="buy.yaml" time="11" status="SUCCESS"/>
  <testcase name="TC-002 no card key" classname="TC-002 no card key" file="other.yaml" time="11" status="SUCCESS"/>
</testsuite></testsuites>"""
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "maestro.xml")
    open(p, "w", encoding="utf-8").write(MAESTRO)
    mrows, _m = parse_junit_xml(p)
check("Maestro: the card key rides in the flow name", mrows[0]["tc_uid"] == "ONODE-12::TC-001", mrows[0])
check("...and a case id is never taken for a card key (unlinked, not mislinked)", mrows[1]["tc_uid"] is None, mrows[1])

print("\n== 4. _ingest ==")
import tools.sync_test_results as tsr  # noqa: E402

got = []
orig_any = tsr.sync_any_results
tsr.sync_any_results = lambda p, **k: got.append((os.path.basename(p), k.get("source"))) or {
    "success": True, "status": "ok"}
try:
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "playwright"))
        for f in ("node_demo.json", "node_demo-junit.xml", "other-junit.xml", "log.xml"):
            open(os.path.join(d, "playwright", f), "w").write("x")
        old = os.path.join(d, "playwright", "stale-junit.xml")
        open(old, "w").write("x")
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        out = ci._ingest(d, source="olympus", since=time.time() - 60)
finally:
    tsr.sync_any_results = orig_any
names = sorted(g[0] for g in got)
check("the JSON is ingested and its JUnit twin is not (one run, stored once)",
      "node_demo.json" in names and "node_demo-junit.xml" not in names, names)
check("a JUnit with no JSON twin is ingested", "other-junit.xml" in names, names)
check("a stale report and a non-report xml are not", "stale-junit.xml" not in names and "log.xml" not in names, names)

print("\n== 5. github-actions collect ==")
calls = []
ci._run = lambda cmd, **k: calls.append(cmd) or (
    '[{"databaseId": 77, "url": "https://github.com/x/y/actions/runs/77"}]' if cmd[1:3] == ["run", "list"] else "")
ingested = []
orig_ing = ci._ingest
ci._ingest = lambda folder, **k: ingested.append(k) or "ok"
try:
    ci.collect("GHA-3")
finally:
    ci._run, ci._ingest = orig_run, orig_ing
check("the newest finished run is downloaded", any(c[1:4] == ["run", "download", "77"] for c in calls), calls)
check("...and ingested with its run id and URL",
      ingested == [{"source": "github-actions", "build": 77, "log_url": "https://github.com/x/y/actions/runs/77"}], ingested)
check("jenkins / none push their own — nothing to collect", "nothing to collect" in ci.collect("ONODE-8"))

roles.declared_project = orig_decl
print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
