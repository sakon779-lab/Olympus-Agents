# -*- coding: utf-8 -*-
"""Every project reaches the KB, not just the two that were written into a table (3 Nov 2026).

Found on ONODE after four merged cards: tickets and CSV test cases were in the graph, but
  - 0 CodeNodes — the merge autosync looked its repo up in a hand-kept {PLRS, SCRUM} table
  - 0 TestScripts — only run_robot_test synced a suite; a Playwright suite never reached the KB,
    so every case read as NOT automated while its spec was green on main
  - the 30-minute daemon had been dead since 26 Aug — the child wrote cp874 on a Thai console,
    one emoji raised 'charmap', and the UTF-8 decode of that output killed the round

  1. _codesync_target: any registered project (DEV_REPO_URL_<PREFIX>) → Apollo's own clone;
     PLRS/SCRUM keep their clone (CodeNode ids are absolute paths); unregistered → None
  2. sync_spec_pipeline: `test("TC-001 …")` → one TestScript per case, keyed <KEY>::TC-001
  3. Artemis syncs the specs its branch changed after the gates pass — and only those
  4. the daemon's child runs with UTF-8 I/O and its output decodes with errors="replace"

No network, no Neo4j. Run: python evals/test_kb_sync_coverage.py
"""
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


print("== 1. code autosync finds every registered project ==")
import a2a.choreography as ch  # noqa: E402

os.environ["DEV_REPO_URL_ZZT"] = "https://github.com/example/zz-tool.git"
os.environ["CODESYNC_EPIC_ZZT"] = "ZZT-1"
try:
    t = ch._codesync_target("ZZT-7")
    # 12 Nov 2026: the project's EPIC, never the merged card (test_project_epic.py)
    check("a registered project → Apollo's clone, bound to the project's epic",
          t is not None and t[0].endswith("zz-tool_Apollo") and t[1] == "ZZT-1", t)
    check("PLRS keeps its legacy clone and epic (absolute CodeNode ids)",
          ch._codesync_target("PLRS-12") == ch._CODESYNC_LEGACY["PLRS"])
    check("an unregistered project → None (never a guess)", ch._codesync_target("NOPE-1") is None)
finally:
    os.environ.pop("DEV_REPO_URL_ZZT", None)
    os.environ.pop("CODESYNC_EPIC_ZZT", None)
src = open(os.path.join(ROOT, "a2a", "choreography.py"), encoding="utf-8").read()
check("the old two-project table is gone", "_CODESYNC_REPOS" not in src)

print("\n== 2. a Playwright spec becomes TestScripts ==")
import tools.sync_test_pipeline as stp  # noqa: E402

SPEC = '''import { test, expect } from "../../resources/playwright/fixtures";
test.describe("X-1", () => {
  test("TC-001 rejects an empty plate", async ({ api }) => {
    expect((await api.post("/p", { data: {} })).status()).toBe(400);
  });
  test(`TC-002 buys a pass`, async ({ api }) => {
    expect((await api.post("/p", { data: { plate: "A" } })).status()).toBe(201);
  });
  test("helper without a case id", async () => {});
});
'''
written = {}
orig_emb, orig_write = stp.get_text_embedding, stp._write_scripts
stp.get_text_embedding = lambda text: [0.0] * 4
stp._write_scripts = lambda key, path, scripts, valid: written.update(key=key, scripts=scripts, valid=valid) or {"success": True}
try:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "X-1.spec.ts")
        open(p, "w", encoding="utf-8").write(SPEC)
        res = stp.sync_spec_pipeline("X-1", p)
    check("sync succeeds", res.get("success"), res)
    check("one script per TC- test, both quote styles", written.get("valid") == ["TC-001", "TC-002"], written.get("valid"))
    check("keyed <KEY>::TC-xxx like the CSV's TestCase", [s["tc_uid"] for s in written["scripts"]] == ["X-1::TC-001", "X-1::TC-002"])
    check("each chunk is that test's own body", "empty plate" in written["scripts"][0]["chunk_text"]
          and "buys a pass" not in written["scripts"][0]["chunk_text"])
finally:
    stp.get_text_embedding, stp._write_scripts = orig_emb, orig_write

print("\n== 3. Artemis syncs the specs this branch changed, after a pass ==")
settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as aa  # noqa: E402
import core.tools.git_ops as go  # noqa: E402

synced = []
orig_git, orig_sync = go.run_git_cmd, stp.sync_spec_pipeline
with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "tests", "node_demo"))
    for f in ("ONODE-8.spec.ts", "harness.spec.ts"):
        open(os.path.join(ws, "tests", "node_demo", f), "w").write("x")
    go.run_git_cmd = lambda cmd, cwd=None, **k: ("tests/node_demo/ONODE-8.spec.ts\ntest_designs/ONODE-8.csv"
                                                 if "diff" in cmd else "tests/node_demo/harness.spec.ts")
    stp.sync_spec_pipeline = lambda key, path: synced.append((key, os.path.basename(path))) or {"success": True}
    try:
        out = aa._sync_changed_specs(ws)
    finally:
        go.run_git_cmd, stp.sync_spec_pipeline = orig_git, orig_sync
check("the card's changed spec is synced under its key", synced == [("ONODE-8", "ONODE-8.spec.ts")], synced)
check("a spec with no card key (harness) is not", all(s[1] != "harness.spec.ts" for s in synced))
check("...and the report says so", "KB sync tests/node_demo/ONODE-8.spec.ts: OK" in out, out)
asrc = open(os.path.join(ROOT, "agents", "artemis", "agent.py"), encoding="utf-8").read()
body = asrc.split("def run_project_checks", 1)[1].split("\ndef ", 1)[0]
check("run_project_checks syncs only when the gates passed", 'if res.get("ok"):' in body
      and body.index('if res.get("ok"):') < body.index("_sync_changed_specs("))

print("\n== 4. the daemon's child speaks UTF-8 ==")
dsrc = open(os.path.join(ROOT, "run_kb_sync.py"), encoding="utf-8").read()
runner = dsrc.split("def _default_runner", 1)[1].split("\ndef ", 1)[0]
check("PYTHONIOENCODING=utf-8 for the child", 'PYTHONIOENCODING="utf-8"' in runner and "env=env" in runner)
check("its output decodes with errors='replace'", 'errors="replace"' in runner)

print("\n== 5. the retired-case reconciler sees Playwright suites ==")
from tools.reconcile_retired_cases import _suites_on_disk  # noqa: E402

with tempfile.TemporaryDirectory() as qa:
    os.makedirs(os.path.join(qa, "tests", "node_demo"))
    open(os.path.join(qa, "tests", "node_demo", "ONODE-8.spec.ts"), "w", encoding="utf-8").write(SPEC)
    open(os.path.join(qa, "tests", "PLRS-1.robot"), "w", encoding="utf-8").write("TC-001 x\n    Log  y\n")
    suites = _suites_on_disk(qa)
check("a spec's TC ids count as a suite on disk (else 70+ green cases read 'suite deleted')",
      suites.get("ONODE-8") == {"TC-001", "TC-002"}, suites)
check("...and .robot suites still do", suites.get("PLRS-1") == {"TC-001"}, suites)

print("\n== 6. Playwright verdicts reach TestCase.last_status ==")
import json  # noqa: E402
import time  # noqa: E402
from tools.sync_test_results import parse_playwright_json  # noqa: E402

REPORT = {"stats": {"startTime": "2026-11-03T08:49:53.415Z", "duration": 3069.5},
          "suites": [{"title": "ONODE-8.spec.ts", "file": "ONODE-8.spec.ts", "specs": [], "suites": [
              {"title": "ONODE-8 — buy", "file": "ONODE-8.spec.ts", "specs": [
                  {"title": "TC-001 buys", "file": "ONODE-8.spec.ts", "line": 36,
                   "tests": [{"results": [{"status": "passed", "duration": 290}]}]},
                  {"title": "TC-002 declined", "file": "ONODE-8.spec.ts", "line": 63,
                   "tests": [{"results": [{"status": "failed", "duration": 120, "errors": [
                       {"message": "\x1b[31mExpected: 402\x1b[39m Received: 500"}]}]}]},
                  {"title": "TC-003 retried", "file": "ONODE-8.spec.ts", "line": 90,
                   "tests": [{"results": [{"status": "failed", "duration": 50},
                                          {"status": "passed", "duration": 60}]}]},
                  {"title": "TC-004 slow gateway", "file": "ONODE-8.spec.ts", "line": 99,
                   "tests": [{"results": [{"status": "timedOut", "duration": 30000}]}]}]}]},
              {"title": "harness.spec.ts", "file": "harness.spec.ts", "specs": [
                  {"title": "db round trip", "file": "harness.spec.ts", "line": 9,
                   "tests": [{"results": [{"status": "passed", "duration": 100}]}]}], "suites": []}]}
with tempfile.TemporaryDirectory() as d:
    rp = os.path.join(d, "node_demo.json")
    open(rp, "w", encoding="utf-8").write(json.dumps(REPORT))
    rows, meta = parse_playwright_json(rp)
by = {r["test_name"]: r for r in rows}
check("one row per test, keyed <KEY>::TC-xxx", by["TC-001 buys"]["tc_uid"] == "ONODE-8::TC-001", by.keys())
check("passed → PASS, failed → FAIL, timedOut → FAIL",
      [by[t]["status"] for t in ("TC-001 buys", "TC-002 declined", "TC-004 slow gateway")] == ["PASS", "FAIL", "FAIL"])
check("a retry that passed is a pass (the LAST attempt is the verdict)", by["TC-003 retried"]["status"] == "PASS")
check("the error is kept without terminal colour codes",
      by["TC-002 declined"]["error_message"] == "Expected: 402 Received: 500", by["TC-002 declined"]["error_message"])
check("a test of no card (harness) carries no tc_uid", by["db round trip"]["tc_uid"] is None)
check("start time and duration come from the report", meta["duration_s"] == 3.07 and meta["started_at"].year == 2026)

calls = []
import tools.sync_test_results as tsr  # noqa: E402
orig_pw = tsr.sync_playwright_results
tsr.sync_playwright_results = lambda p, source="local", **k: calls.append((os.path.basename(p), source)) or {
    "success": True, "status": "✅ linked all 4 executed card test(s)"}
try:
    with tempfile.TemporaryDirectory() as ws:
        os.makedirs(os.path.join(ws, "results", "playwright"))
        old = os.path.join(ws, "results", "playwright", "stale.json")
        open(old, "w").write("{}")
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        since = time.time() - 5
        open(os.path.join(ws, "results", "playwright", "node_demo.json"), "w").write("{}")
        out = aa._sync_run_results(ws, since)
finally:
    tsr.sync_playwright_results = orig_pw
check("Artemis ingests the report THIS run wrote, as source 'artemis'", calls == [("node_demo.json", "artemis")], calls)
check("...a stale report from an earlier run is not re-reported", all(c[0] != "stale.json" for c in calls))
check("...and says so in the run's report", "results node_demo.json: ✅ linked" in out, out)
body = asrc.split("def run_project_checks", 1)[1].split("\ndef ", 1)[0]
check("results are synced on red runs too (outside the `if ok`)",
      "_sync_run_results(workspace, since=started)" in body
      and body.index("_sync_run_results(") > body.index("_sync_changed_specs("))

print("== a retired test's script leaves the graph when its file is synced again (16 Nov 2026) ==")
# ONODE-64 retired ONODE-58 TC-009 and ONODE-60 TC-016. The CSV sync pruned the TestCase first; the
# script cleanup looked for stale scripts THROUGH their TestCase, so the two scripts could never be
# found again and every round's coverage check said "stale TestScript" until a person cleaned up.
try:
    _drv = stp.get_neo4j_driver()
    with _drv.session() as _s:
        _s.run("RETURN 1")
except Exception as e:  # noqa: BLE001
    print(f"  SKIP Neo4j unreachable ({e}) — graph-tier check NOT run")
    _drv = None
if _drv:
    ZK, ZF = "ZZEVAL-81", "tests/zz_eval/ZZEVAL-81.spec.ts"

    def _zz_clean(s):
        s.run("MATCH (n) WHERE (n:TestScript OR n:TestCase) AND n.tc_uid STARTS WITH 'ZZEVAL-81::' DETACH DELETE n")
        s.run("MATCH (t:Ticket {id: 'ZZEVAL-81'}) DETACH DELETE t")

    def _zz_script(tc):
        return {"tc_uid": f"{ZK}::{tc}", "tc_id": tc, "name": f"{tc} x", "file_path": ZF,
                "chunk_text": f"test('{tc} x')", "embedding": [0.0] * 8, "tags": []}
    try:
        with _drv.session() as _s:
            _zz_clean(_s)
            _s.run("MERGE (t:Ticket {id: $k}) WITH t UNWIND ['TC-001', 'TC-009'] AS c "
                   "MERGE (tc:TestCase {tc_uid: $k + '::' + c}) SET tc.tc_id = c MERGE (tc)-[:VALIDATES]->(t)", k=ZK)
        stp._write_scripts(ZK, ZF, [_zz_script("TC-001"), _zz_script("TC-009")], ["TC-001", "TC-009"])
        with _drv.session() as _s:
            # the row is retired: the CSV sync prunes the TestCase BEFORE the spec loses its test
            _s.run("MATCH (tc:TestCase {tc_uid: 'ZZEVAL-81::TC-009'}) DETACH DELETE tc")
            n0 = _s.run("MATCH (ts:TestScript {file_path: $f}) RETURN count(ts) AS n", f=ZF).single()["n"]
        res = stp._write_scripts(ZK, ZF, [_zz_script("TC-001")], ["TC-001"])
        with _drv.session() as _s:
            left = [r["id"] for r in _s.run("MATCH (ts:TestScript {file_path: $f}) RETURN ts.tc_id AS id", f=ZF)]
        check("the script of the retired test is deleted although its TestCase is already gone",
              n0 == 2 and left == ["TC-001"] and "Deleted 1 stale" in str(res.get("message")), (n0, left, res))
        with _drv.session() as _s:
            _s.run("MERGE (t:Ticket {id: 'ZZEVAL-82'}) MERGE (tc:TestCase {tc_uid: 'ZZEVAL-82::TC-009'}) "
                   "SET tc.tc_id = 'TC-009' MERGE (tc)-[:VALIDATES]->(t) "
                   "MERGE (ts:TestScript {tc_uid: 'ZZEVAL-82::TC-009', file_path: $f}) SET ts.tc_id = 'TC-009'", f=ZF)
        stp._write_scripts(ZK, ZF, [_zz_script("TC-001")], ["TC-001"])
        with _drv.session() as _s:
            other = _s.run("MATCH (ts:TestScript {tc_uid: 'ZZEVAL-82::TC-009'}) RETURN count(ts) AS n").single()["n"]
            _s.run("MATCH (n) WHERE (n:TestScript OR n:TestCase) AND n.tc_uid STARTS WITH 'ZZEVAL-82::' DETACH DELETE n")
            _s.run("MATCH (t:Ticket {id: 'ZZEVAL-82'}) DETACH DELETE t")
        check("…and only THIS card's scripts in the file are judged (another card's stays)", other == 1, other)
    finally:
        with _drv.session() as _s:
            _zz_clean(_s)
        _drv.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
