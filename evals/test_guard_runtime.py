# -*- coding: utf-8 -*-
"""Guardrails run FROM the role file (phase 2, 2 Nov 2026) — core/guard_runtime.run_tool.

The role file now decides what runs, not just what is described. This eval proves it on the real
runner and the real loops, with the tools and the LLM stubbed:

  1. a hook runs only while the role declares its guardrail — drop the id and it is gone
  2. a stack-bound hook runs only under its stack
  3. Block short-circuits: the tool never executes; Note/Rewrite reach the model
  4. the moved guards behave as they did inline: tests-must-pass, no-CSV (pull + retry first),
     lookup cap, repeat-call, role tools
  5. per-run guard state rides the LangGraph checkpoint: a pass recorded before an LLM outage
     still lets the commit through after resume

    python evals/test_guard_runtime.py
"""
import dataclasses
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="guard_rt_")
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core import guard_runtime as GR  # noqa: E402
from core import guardrails as G  # noqa: E402
from core import roles as R  # noqa: E402
from core.llm_client import LLMQueryError  # noqa: E402

PASS = FAIL = 0


def _always_block(ctx):  # a synthetic stack-bound hook for section 2 (resolved as __main__:…)
    return GR.Block("stack-bound hook ran")


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


RAN = []


def fake_exec(outputs=None):
    outputs = outputs or {}

    def run(action, args):
        RAN.append(action)
        out = outputs.get(action, f"✅ {action} ok")
        return {"success": not str(out).startswith("❌"), "output": out}
    return run


orig_load = R.load_role


def with_role(agent, **changes):
    real = orig_load(agent)
    alt = dataclasses.replace(real, **changes)
    R.load_role = lambda a: alt if a == agent else orig_load(a)


def restore():
    R.load_role = orig_load


print("== 1. the role file decides which hooks run ==")
GR.reset()
RAN.clear()
res = GR.run_tool("Artemis", "git_commit", {"message": "m"}, fake_exec())
check("declared tests-must-pass blocks a commit before any green run",
      res.get("blocked") and res["guardrail"] == "completion.tests_must_pass" and RAN == [], res)
role = orig_load("Artemis")
with_role("Artemis", guardrails=[g for g in role.guardrails if g != "completion.tests_must_pass"])
try:
    GR.reset()
    RAN.clear()
    res = GR.run_tool("Artemis", "git_commit", {"message": "m"}, fake_exec())
    check("drop the id from role.md → the same commit runs", not res.get("blocked") and RAN == ["git_commit"], res)
finally:
    restore()

print("\n== 2. a stack-bound hook runs only under its stack ==")
G.REGISTRY["test.only_playwright"] = G.Guardrail(
    "test.only_playwright", "tool", "x", "eval", {"Artemis": ("core.guard_hooks:role_tools_before", ())},
    ("playwright",), {"before_tool": "__main__:_always_block"})
with_role("Artemis", guardrails=list(role.guardrails) + ["test.only_playwright"])
try:
    for stack, want in (("robot-framework", False), ("playwright", True)):
        os.environ["ARTEMIS_STACK"] = stack
        GR.reset()
        RAN.clear()
        res = GR.run_tool("Artemis", "list_files", {"directory": "."}, fake_exec())
        check(f"under {stack}: hook {'runs' if want else 'does not run'}",
              bool(res.get("blocked")) == want and (RAN == [] if want else RAN == ["list_files"]), res)
finally:
    os.environ.pop("ARTEMIS_STACK", None)
    G.REGISTRY.pop("test.only_playwright")
    restore()

print("\n== 3-4. the moved guards, through the runner ==")
GR.reset()
RAN.clear()
ex = fake_exec({"run_robot_test": "✅ Tests Passed: 3/3", "run_project_checks": "Repo gates: PASSED"})
GR.run_tool("Artemis", "run_robot_test", {"file_path": "tests/a.robot"}, ex)
check("after a green robot run the commit runs", not GR.run_tool("Artemis", "git_commit", {}, ex).get("blocked"))
GR.run_tool("Artemis", "write_file", {"file_path": "tests/a.robot"}, ex)
check("re-writing the suite invalidates the pass", GR.run_tool("Artemis", "git_push", {}, ex).get("blocked"))
GR.run_tool("Artemis", "write_file", {"file_path": "README.md"}, ex)
GR.run_tool("Artemis", "run_project_checks", {}, ex)
check("a gates PASSED (playwright's runner) also clears it", not GR.run_tool("Artemis", "create_pr", {}, ex).get("blocked"))

import core.tools.git_ops as gops  # noqa: E402
import core.tools.file_ops as fops  # noqa: E402
pulls = []
orig_git, orig_read = gops.run_git_cmd, fops.read_file
gops.run_git_cmd = lambda cmd, cwd=None, **k: pulls.append(cmd) or ""
try:
    fops.read_file = lambda p: "❌ Error: File not found at test_designs/PLRS-9.csv"
    GR.reset()
    res = GR.run_tool("Artemis", "read_file", {"file_path": "test_designs/PLRS-9.csv"},
                      fake_exec({"read_file": "❌ Error: File not found at test_designs/PLRS-9.csv"}))
    check("missing CSV: pulled once, then rewritten into the BLOCKER directive",
          pulls == ["git pull"] and "TEST DESIGN CSV NOT FOUND" in res["output"] and "BLOCKED: no test design CSV" in res["output"],
          res["output"][:200])
    fops.read_file = lambda p: "CaseID,Steps\nTC-001,x"
    res = GR.run_tool("Artemis", "read_file", {"file_path": "test_designs/PLRS-9.csv"},
                      fake_exec({"read_file": "❌ Error: File not found at test_designs/PLRS-9.csv"}))
    check("…and when the pull brings it, the CSV is served instead", res["output"].startswith("ℹ️ CSV appeared")
          and "TC-001" in res["output"])
    res = GR.run_tool("Artemis", "read_file", {"file_path": "test_designs/PLRS-9.csv"},
                      fake_exec({"read_file": "CaseID,Expected\nTC-1,Lot not found"}))
    # left alone by the no-CSV hook; the repo-file fence (OLY-62) still wraps it, the rows untouched
    check("a CSV that merely contains 'not found' is left alone", "\nCaseID,Expected\nTC-1,Lot not found\n" in res["output"]
          and "CSV NOT FOUND" not in res["output"], res["output"][:200])
finally:
    gops.run_git_cmd, fops.read_file = orig_git, orig_read

GR.reset()
RAN.clear()
outs = [GR.run_tool("Artemis", "search_robot_syntax", {"query": f"q{i}"}, fake_exec(), step=10, max_steps=50)
        for i in range(7)]
check("6 lookups run, the 7th is refused with a push to write",
      not any(o.get("blocked") for o in outs[:6]) and outs[6].get("blocked") and "6-8 cases" in outs[6]["output"]
      and "40 step(s) left" in outs[6]["output"] and RAN.count("search_robot_syntax") == 6, outs[6])
GR.run_tool("Artemis", "write_file", {"file_path": "tests/a.robot"}, fake_exec())
check("any other action resets the count", not GR.run_tool("Artemis", "search_robot_syntax", {"query": "z"}, fake_exec()).get("blocked"))
# ONODE-24 (6 Nov 2026): 46 read_file calls in a row, never a write — the cap counted only
# syntax lookups. Any read-only tool now counts; 12 in a row is the limit.
GR.run_tool("Artemis", "write_file", {"file_path": "x", "content": "y"}, fake_exec())   # resets
RAN.clear()
outs = [GR.run_tool("Artemis", "read_file" if i % 3 else "list_files", {"file_path": f"f{i}", "directory": "."},
                    fake_exec(), step=20, max_steps=50) for i in range(13)]
check("12 reads of any kind run, the 13th is refused with a push to write",
      all(not o.get("blocked") for o in outs[:12]) and outs[12].get("blocked")
      and "read-only calls" in outs[12]["output"] and "30 step(s) left" in outs[12]["output"]
      and len([r for r in RAN if r in ("read_file", "list_files")]) == 12, outs[12])
check("a write resets the read count", not GR.run_tool("Artemis", "write_file", {"file_path": "x", "content": "y"}, fake_exec()).get("blocked")
      and not GR.run_tool("Artemis", "read_file", {"file_path": "again"}, fake_exec()).get("blocked"))

GR.reset()
RAN.clear()
same = fake_exec({"git_pull": "Nothing to pull — already up to date."})
r = [GR.run_tool("Athena", "git_pull", {}, same) for _ in range(4)]
check("repeat-call: the 3rd identical answer carries the STOP directive", "STOP REPEATING" in r[2]["output"], r[2])
check("…and the 4th is skipped without running", r[3].get("blocked") and RAN.count("git_pull") == 3, (r[3], RAN))

# ONODE-29 (7 Nov 2026): 12 other cards' CSVs, 14 of 25 steps. Own card and modifies.cards free;
# the 4th other card is refused with a push to design.
GR.reset()
RAN.clear()
import core.agent_context as _ac  # noqa: E402
import core.tools.apollo_client as _apc  # noqa: E402
_prev_key, _prev_gdc = _ac.get_issue_key(), _apc.get_design_contract
_ac.set_issue_key("ONODE-29")
_apc.get_design_contract = lambda k: {"modifies": {"cards": {"ONODE-23": ["TC-003"]}}} if k == "ONODE-29" else {}
try:
    free = [GR.run_tool("Athena", "read_file", {"file_path": p}, fake_exec(), step=5, max_steps=25) for p in
            ("test_designs/ONODE-29.csv", "test_designs/ONODE-23.csv", "test_designs/ONODE-23.csv", "test_designs/ONODE-29.csv")]
    others = [GR.run_tool("Athena", "read_file", {"file_path": f"test_designs/ONODE-{k}.csv"}, fake_exec(), step=10, max_steps=25)
              for k in (12, 15, 16, 24)]
    check("own card's CSV and a modifies.cards card are always readable", not any(o.get("blocked") for o in free))
    check("3 other cards' CSVs run, the 4th is refused naming the three and the steps left",
          not any(o.get("blocked") for o in others[:3]) and others[3].get("blocked")
          and "ONODE-12, ONODE-15, ONODE-16" in others[3]["output"] and "15 step(s) left" in others[3]["output"]
          and "modifies.cards" in others[3]["output"], others[3])
    check("a re-read of one already counted is not a new card",
          not GR.run_tool("Athena", "read_file", {"file_path": "test_designs/ONODE-12.csv"}, fake_exec()).get("blocked"))
    check("a non-CSV read and the own CSV are untouched after the cap",
          not GR.run_tool("Athena", "read_file", {"file_path": ".olympus/gates.json"}, fake_exec()).get("blocked")
          and not GR.run_tool("Athena", "read_file", {"file_path": "test_designs/ONODE-29.csv"}, fake_exec()).get("blocked"))
    _ac.set_issue_key(None)
    check("no card on the thread: no cap", not GR.run_tool("Athena", "read_file", {"file_path": "test_designs/ONODE-99.csv"}, fake_exec()).get("blocked"))
finally:
    _ac.set_issue_key(_prev_key)
    _apc.get_design_contract = _prev_gdc

# the PR save_test_design opens itself counts for completion.pr_required (ONODE-29: PR #253 open, task_complete refused)
import agents.athena.agent as _ath  # noqa: E402
check("Athena: a reply cut at the output cap (an unclosed fence) is recognised",
      _ath._looks_truncated('{"action": "save_test_design"}\n```json\n[{"CaseID": "TC-001"') is True
      and _ath._looks_truncated('x\n```json\n[]\n```\n') is False and _ath._looks_truncated("") is False)
check("Athena: a save output carrying the delivered PR counts as the PR",
      _ath._delivered_pr("[SUCCESS] Test Design Saved …\n✅ PR Created: https://github.com/sakon779-lab/qa-automation-repo/pull/253")
      and _ath._delivered_pr("✅ PR already exists for this branch — nothing to create")
      and not _ath._delivered_pr("[SUCCESS] Test Design Saved\n⚠️ Auto-delivery failed: boom"))

GR.reset()
res = GR.run_tool("Hephaestus", "save_test_design", {}, fake_exec())
check("role tools: a tool the role does not grant is refused before it runs",
      res.get("blocked") and "not granted to Hephaestus" in res["output"])

print("\n== 5. guard state survives a halt and a resume ==")
settings.CURRENT_AGENT_NAME = "Artemis"
import agents.artemis.agent as aa  # noqa: E402
script = ['{"action": "run_project_checks", "args": {}}', LLMQueryError("outage"),
          '{"action": "git_commit", "args": {"message": "m"}}',
          '{"action": "task_complete", "args": {"summary": "ok"}}']
aa.query_qwen_with_retry = lambda h, **k: (lambda r: (_ for _ in ()).throw(r) if isinstance(r, Exception) else r)(script.pop(0))
RAN.clear()
aa.execute_tool_dynamic = fake_exec({"run_project_checks": "Repo gates: PASSED"})
# the commit here is faked, so the REAL workspace stays identical to origin/main and git would
# rightly say "nothing to publish" (the 8 Nov rule) — this section is about the guard state
aa._nothing_to_publish = lambda ws: False
os.environ["ARTEMIS_STACK"] = "playwright"
try:
    first = aa.run_artemis_task("Automate PLRS-9.", job_id="guard_rt_resume")
    saved = aa.checkpoint_state("guard_rt_resume")
    check("halted after the green run, guard state checkpointed",
          first is None and saved.get("guard_state", {}).get("completion.tests_must_pass", {}).get("passed") is True,
          saved.get("guard_state"))
    GR.reset()                                   # a new process would start with nothing
    out = aa.run_artemis_task("Automate PLRS-9.", job_id="guard_rt_resume", resume=True)
    check("after resume the commit is allowed (the pass was remembered)", "git_commit" in RAN and out == "ok",
          (RAN, out))
finally:
    os.environ.pop("ARTEMIS_STACK", None)

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

