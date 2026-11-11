# -*- coding: utf-8 -*-
"""A Maestro flow is a suite file to every reader (11 Nov 2026).

Maestro suites are ONE FILE PER CASE in a folder named for the card: tests/<svc>/<KEY>/<CaseID>.yaml.
Four readers knew only `.robot` and `.spec/.test.*`: the retired-cases drift check (ONODE-14's 11
flows read as a "deleted suite" every KB sync round), the KB coverage check (never looked at a
mobile suite), Artemis's post-green KB sync (the flows never became TestScripts) and the
tests-must-pass guard (writing a flow after a green run did not re-arm it). Now core/suite_files
is the one definition. Real git for the coverage reader; no Neo4j, no network.
"""
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"

from core import guard_hooks as gh  # noqa: E402
from core.suite_files import flow_case, is_suite_file  # noqa: E402
from tools import reconcile_retired_cases as rr  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


print("== one definition: which files are suites ==")
check("a Maestro flow <KEY>/<CaseID>.yaml is a suite file",
      is_suite_file("tests/node_demo_mobile/ONODE-14/TC-001.yaml"))
check("…on a Windows path too", is_suite_file(r"D:\q\tests\m\ONODE-14\TC-011.yml"))
check("a subflow or config yaml is not", not is_suite_file("tests/m/common/login.yaml")
      and not is_suite_file("tests/m/ONODE-14/config.yaml") and not is_suite_file(".olympus/gates.json"))
check("Robot and Playwright still are", is_suite_file("tests/p/PLRS-9.robot")
      and is_suite_file("tests/n/ONODE-8.spec.ts"))
check("the flow's card and case come from its path",
      flow_case(r"tests\m\onode-14\tc-003.yaml") == ("ONODE-14", "TC-003"))

print("\n== the drift readers see the flows ==")
check("suite_key of a flow = its folder's card", rr.suite_key("tests/m/ONODE-14/TC-001.yaml") == "ONODE-14")
check("suite_tc_ids of a flow = its file's case", rr.suite_tc_ids("tests/m/ONODE-14/TC-001.yaml", "appId: x") == {"TC-001"})
qa = tempfile.mkdtemp(prefix="suites_")
for rel in ("tests/m/ONODE-14/TC-001.yaml", "tests/m/ONODE-14/TC-002.yaml", "tests/m/common/login.yaml",
            "tests/p/PLRS-9.robot", "tests/n/ONODE-8.spec.ts"):
    os.makedirs(os.path.dirname(os.path.join(qa, rel)), exist_ok=True)
    body = {"robot": "*** Test Cases ***\nTC-001 x\n", "ts": 'test("TC-004 y", async () => {})\n'}
    open(os.path.join(qa, rel), "w").write(body.get(rel.rsplit(".", 1)[-1], "appId: demo\n"))
disk = rr._suites_on_disk(qa)
check("retired-cases: the flows are ONODE-14's suite, the subflow is nobody's",
      disk.get("ONODE-14") == {"TC-001", "TC-002"} and "common" not in str(disk), disk)
check("…and Robot/Playwright are read as before", disk.get("PLRS-9") == {"TC-001"} and disk.get("ONODE-8") == {"TC-004"}, disk)

remote = tempfile.mkdtemp(prefix="suites_remote_")
subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
g = lambda *a: subprocess.run(["git", "-C", qa, *a], check=True, capture_output=True)  # noqa: E731
g("init", "-q", "-b", "main")
g("-c", "user.email=e@x", "-c", "user.name=e", "add", "-A")
g("-c", "user.email=e@x", "-c", "user.name=e", "commit", "-qm", "suites")
g("remote", "add", "origin", remote)
g("push", "-q", "origin", "main")
from tools import check_kb_coverage as cov  # noqa: E402
delivered = cov.delivered_suites(qa)
check("KB coverage: a mobile suite on QA main is counted (it was never checked)",
      delivered.get("ONODE-14", {}).get("tcs") == {"TC-001", "TC-002"}, delivered)

print("\n== the writer: a flow becomes its TestScript ==")
from tools import sync_test_pipeline as stp  # noqa: E402
seen = {}
_emb, _write = stp.get_text_embedding, stp._write_scripts
stp.get_text_embedding = lambda t: [0.1] * 1024
stp._write_scripts = lambda key, fp, scripts, valid: seen.update(key=key, fp=fp, scripts=scripts, valid=valid) or {"success": True}
try:
    flow = os.path.join(qa, "tests/m/ONODE-14/TC-002.yaml")
    open(flow, "w").write("appId: demo\nname: 'TC-002 quote shows price'\n---\n- launchApp\n")
    res = stp.sync_flow_pipeline(flow)
    bad = stp.sync_flow_pipeline(os.path.join(qa, "tests/m/common/login.yaml"))
finally:
    stp.get_text_embedding, stp._write_scripts = _emb, _write
check("one TestScript keyed <KEY>::<CaseID>, named by the flow's own name",
      res.get("success") and seen["key"] == "ONODE-14" and seen["valid"] == ["TC-002"]
      and seen["scripts"][0]["tc_uid"] == "ONODE-14::TC-002"
      and seen["scripts"][0]["name"] == "TC-002 quote shows price", seen)
check("a yaml that is not a flow is refused, never written", bad.get("success") is False, bad)

print("\n== the tests-must-pass guard: writing a flow re-arms it ==")
ctx = SimpleNamespace(action="write_file", args={"file_path": "tests/m/ONODE-14/TC-001.yaml"},
                      state={"passed": True}, result={"output": "ok"})
gh.tests_must_pass_after(ctx)
check("a green run followed by a flow write is no longer a pass", ctx.state["passed"] is False, ctx.state)
ctx = SimpleNamespace(action="write_file", args={"file_path": "tests/m/common/login.yaml"},
                      state={"passed": True}, result={"output": "ok"})
gh.tests_must_pass_after(ctx)
check("…a subflow is not a suite file, it does not", ctx.state["passed"] is True, ctx.state)

import agents.artemis.agent as aa  # noqa: E402
check("Artemis's own test-file check agrees", aa._is_test_file("tests/m/ONODE-14/TC-001.yaml")
      and not aa._is_test_file("tests/m/common/login.yaml"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
