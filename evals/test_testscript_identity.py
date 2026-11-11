# -*- coding: utf-8 -*-
"""One TestScript per (test case, file in the QA repo), whoever writes it (10 Nov 2026).

The node was keyed by the writer's local path: Jenkins wrote ../qa-content/tests/…, Artemis and
Athena their workspace clones, a person D:\\Project\\qa-automation-repo — 320 duplicate
TestScripts, plus 120 for files QA main no longer has. sync_test_pipeline.repo_path keys a write
by the path from the repo root; tools/dedupe_test_scripts brings old nodes to that key. Real git
for repo_path; no Neo4j.
"""
import os
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import dedupe_test_scripts as dd  # noqa: E402
from tools import sync_test_pipeline as stp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


print("== repo_path: the same file has one name, wherever the clone is ==")
names = set()
for clone in ("qa_Artemis", "qa_Athena", "qa-content"):
    d = os.path.join(tempfile.mkdtemp(prefix="tsid_"), clone)
    os.makedirs(os.path.join(d, "tests", "payment_service"))
    subprocess.run(["git", "init", "-q", d], check=True)
    f = os.path.join(d, "tests", "payment_service", "SCRUM-29.robot")
    open(f, "w").write("*** Test Cases ***\n")
    names.add(stp.repo_path(f))
    if clone == "qa-content":       # Jenkins' spelling: relative, through ../
        cwd = os.getcwd()
        os.makedirs(os.path.join(os.path.dirname(d), "Olympus-Agents"), exist_ok=True)
        os.chdir(os.path.join(os.path.dirname(d), "Olympus-Agents"))
        names.add(stp.repo_path("../qa-content/tests/payment_service/SCRUM-29.robot"))
        os.chdir(cwd)
check("three clones and Jenkins' ../qa-content spelling give ONE key",
      names == {"tests/payment_service/SCRUM-29.robot"}, names)
check("outside any git repo the path is cut at tests/",
      stp.repo_path(r"C:\nowhere\x\tests\svc\A-1.robot") == "tests/svc/A-1.robot",
      stp.repo_path(r"C:\nowhere\x\tests\svc\A-1.robot"))

print("\n== _write_scripts keys every script by the repo path ==")
seen = {}


class _Sess:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        seen.setdefault("calls", []).append(kw)

        class _C:
            def consume(self):
                class _K:
                    class counters:
                        nodes_deleted = 0
                return _K()
        return _C()


class _Drv:
    def session(self):
        return _Sess()

    def close(self):
        pass


_drv = stp.get_neo4j_driver
stp.get_neo4j_driver = lambda: _Drv()
try:
    stp._write_scripts("SCRUM-29", r"D:\WorkSpace\x_Artemis\tests\payment_service\SCRUM-29.robot",
                       [{"tc_uid": "SCRUM-29::TC-001", "file_path": r"D:\WorkSpace\x_Artemis\tests\payment_service\SCRUM-29.robot"}],
                       ["TC-001"])
finally:
    stp.get_neo4j_driver = _drv
up, clean = seen["calls"][0], seen["calls"][1]
check("the upserted node carries the repo path, not the clone's",
      up["robot_scripts"][0]["file_path"] == "tests/payment_service/SCRUM-29.robot", up)
check("…and the stale-script cleanup matches on that same key",
      clean["file_path"] == "tests/payment_service/SCRUM-29.robot", clean)

print("\n== dedupe plan: stale files go, duplicates collapse to the newest, survivors renamed ==")
rows = [
    {"id": "a", "tc_uid": "S::TC-1", "file_path": "../qa-content/tests/payment_service/S.robot", "updated_at": 5},
    {"id": "b", "tc_uid": "S::TC-1", "file_path": r"D:\WorkSpace\q_Artemis\tests\payment_service\S.robot", "updated_at": 9},
    {"id": "c", "tc_uid": "S::TC-1", "file_path": "../qa-content/tests/S.robot", "updated_at": 1},   # file moved
    {"id": "d", "tc_uid": "S::TC-2", "file_path": "tests/payment_service/S.robot", "updated_at": 3},
]
p = dd.plan(rows, {"tests/payment_service/S.robot"})
check("the copy whose file is not on QA main is deleted", "c" in p["delete"] and p["stale"] == 1, p)
check("of the duplicates the newest stays, the older goes", "b" not in p["delete"] and "a" in p["delete"], p)
check("the survivor is renamed to the repo path", ("b", "tests/payment_service/S.robot") in p["rename"], p)
check("a node already on the repo path is neither renamed nor deleted",
      "d" not in p["delete"] and not any(i == "d" for i, _ in p["rename"]), p)
check("one node per (case, file) remains", p["kept"] == 2, p)
p = dd.plan(rows, {"tests/payment_service/S.robot"}, {"S": {"TC-1"}})
check("a script for a case its suite on main no longer runs is stale (a retired row)",
      "d" in p["delete"] and p["kept"] == 1, p)
p = dd.plan(rows, {"tests/payment_service/S.robot"}, {"OTHER": {"TC-9"}})
check("…a card whose suite the case list does not know is judged by its file only", "d" not in p["delete"], p)

print("\n== the coverage check sees a stale script every round ==")
from core.tools import neo4j_ops  # noqa: E402
from tools import check_kb_coverage as cov  # noqa: E402


class _R(list):
    def single(self):
        return self[0] if self else None


class _S:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        if "VALIDATES" in q:
            return _R([{"tc": "TC-001", "auto": True, "st": "PASS"}])
        if "MATCH (t:TestScript) WHERE t.tc_uid STARTS WITH" in q:
            return _R([{"tc": "TC-001"}, {"tc": "TC-007"}])
        if "embedding IS NULL" in q:
            return _R([{"n": 0}])
        return _R()


class _D:
    def session(self):
        return _S()

    def close(self):
        pass


_d, _s, _t = neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets
neo4j_ops.get_neo4j_driver = lambda: _D()
cov.delivered_suites = lambda repo: {"ONODE-29": {"file": "tests/node_demo/ONODE-29.spec.ts", "tcs": {"TC-001"}}}
cov.code_targets = lambda: {}
try:
    res = cov.scan("unused")
finally:
    neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets = _d, _s, _t
check("TC-007's script outlived its row → a 'stale TestScript' gap naming it",
      ("ONODE-29", "stale TestScript", ["TC-007"]) in res["gaps"], res)
check("…and the hint names the cleanup tool", "dedupe_test_scripts" in cov.report(res), cov.report(res))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
