# -*- coding: utf-8 -*-
"""A team adopts Olympus without editing it (7 Nov 2026).

  1. core/policy.mode_for: default enforce; project "policy" by id and by group ("revision.*");
     env override; a platform invariant cannot be lowered
  2. the hook runtime: off = the hook does not run; advisory = its Block becomes a note and the tool runs
  3. Prometheus: a revision gate set to advisory reports and saves; set to off it is silent
  4. steering: the project's .olympus/steering/{all,<agent>}.md reach the prompt; none = nothing added
  5. MODEL_LIMITS in .env names a team's own model's window
  6. the registry: every revision gate is registered and declared by the role that runs it

No LLM, no network. Run: python evals/test_team_layers.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="team_layers_")

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


import core.policy as pol  # noqa: E402
import core.roles as roles  # noqa: E402

PROJECT = {}
_orig_dp = roles.declared_project
roles.declared_project = lambda key: PROJECT if key == "TEAM-1" else {}

print("== 1. the mode of a guardrail ==")
check("nothing declared → enforce", pol.mode_for("revision.ids_stable", "TEAM-1") == "enforce")
PROJECT["policy"] = {"revision.ids_stable": "advisory", "revision.*": "off", "loop.repeat_call": "nonsense"}
check("an id wins over its group", pol.mode_for("revision.ids_stable", "TEAM-1") == "advisory")
check("a group key covers the rest of its prefix", pol.mode_for("revision.acceptance_kept", "TEAM-1") == "off")
check("an unknown mode is the default", pol.mode_for("loop.repeat_call", "TEAM-1") == "enforce")
os.environ["OLYMPUS_POLICY_REVISION_IDS_STABLE"] = "enforce"
check("the env switch on this machine wins over the project", pol.mode_for("revision.ids_stable", "TEAM-1") == "enforce")
del os.environ["OLYMPUS_POLICY_REVISION_IDS_STABLE"]
PROJECT["policy"]["tool.no_push_protected"] = "off"
check("a platform invariant cannot be lowered", pol.mode_for("tool.no_push_protected", "TEAM-1") == "enforce")
check("another project is untouched", pol.mode_for("revision.acceptance_kept", "OTHER-1") == "enforce")

print("\n== 2. the hook runtime ==")
from core import guard_runtime as GR  # noqa: E402
from core.guard_runtime import Block  # noqa: E402
import core.agent_context as ac  # noqa: E402
ran = []
_oh = GR.active_hooks
GR.active_hooks = lambda agent, point, stack: ([("loop.repeat_call", lambda ctx: Block("stop that"))] if point == "before_tool" else [])
_prev = ac.get_issue_key()
try:
    ac.set_issue_key("TEAM-1")
    exe = lambda a, k: ran.append(a) or {"success": True, "output": "done"}  # noqa: E731
    PROJECT["policy"] = {"loop.repeat_call": "enforce"}
    r = GR.run_tool("Athena", "read_file", {}, exe)
    check("enforce: the Block stops the tool", r.get("blocked") and ran == [], r)
    PROJECT["policy"] = {"loop.repeat_call": "advisory"}
    r = GR.run_tool("Athena", "read_file", {}, exe)
    check("advisory: the tool runs and the refusal arrives as a note", ran == ["read_file"] and "advisory (loop.repeat_call" in r["output"] and "stop that" in r["output"], r)
    ran.clear()
    PROJECT["policy"] = {"loop.repeat_call": "off"}
    r = GR.run_tool("Athena", "read_file", {}, exe)
    check("off: the hook is silent", ran == ["read_file"] and r["output"] == "done", r)
finally:
    GR.active_hooks = _oh
    ac.set_issue_key(_prev)

print("\n== 3. a Prometheus revision gate under the project's policy ==")
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pr  # noqa: E402
advisory = []
fake = lambda c: ["the ids moved"]  # noqa: E731
PROJECT["policy"] = {"revision.ids_stable": "advisory"}
out = pr._policy_gate("revision.ids_stable", fake, {"ticket": "TEAM-1"}, advisory)
check("advisory: no refusal, the finding is a note", out == [] and advisory == ["[revision.ids_stable] the ids moved"], (out, advisory))
PROJECT["policy"] = {"revision.ids_stable": "off"}
advisory.clear()
check("off: nothing at all", pr._policy_gate("revision.ids_stable", fake, {"ticket": "TEAM-1"}, advisory) == [] and advisory == [])
PROJECT["policy"] = {}
check("enforce (the default): the refusal", pr._policy_gate("revision.ids_stable", fake, {"ticket": "TEAM-1"}, advisory) == ["the ids moved"])
check("a gate the role does not declare never runs",
      pr._policy_gate("revision.not_declared_anywhere", fake, {"ticket": "TEAM-1"}, advisory) == [])

print("\n== 4. the team's steering reaches the prompt ==")
import core.tools.git_ops as go  # noqa: E402
ws = tempfile.mkdtemp(prefix="team_ws_")
os.makedirs(os.path.join(ws, ".git"))
_owf, _org = settings.workspace_for, go.run_git_cmd
type(settings).workspace_for = lambda self, agent, key=None: ws
FILES = {"all.md": "In this team a 'member' is a customer with a card; prices are in satang.",
         "athena.md": "Test names are Thai; every row cites the BRD section."}
go.run_git_cmd = lambda cmd, cwd=None, **kw: next((v for k, v in FILES.items() if k in cmd), "fatal: path does not exist")
try:
    roles._STEERING_CACHE.clear()
    st = roles.project_steering("Athena", "TEAM-1")
    check("all.md and athena.md both arrive, each named", "satang" in st and "BRD section" in st and ".olympus/steering/athena.md" in st, st)
    roles._STEERING_CACHE.clear()
    check("another agent gets all.md only", "satang" in roles.project_steering("Hephaestus", "TEAM-1") and "BRD" not in roles.project_steering("Hephaestus", "TEAM-1"))
    roles._STEERING_CACHE.clear()
    FILES.clear()
    check("no steering in the repo → nothing added", roles.project_steering("Athena", "TEAM-2") == "")
    roles._STEERING_CACHE.clear()
    FILES["all.md"] = "x" * 9000
    os.environ["STEERING_MAX_CHARS"] = "1000"
    st = roles.project_steering("Athena", "TEAM-3")
    check("a long steering file is cut at STEERING_MAX_CHARS and says so", len(st) < 1500 and "STEERING_MAX_CHARS=1000" in st)
    del os.environ["STEERING_MAX_CHARS"]
finally:
    type(settings).workspace_for, go.run_git_cmd = _owf, _org
    roles._STEERING_CACHE.clear()

print("\n== 5. a team's own model ==")
from core.model_limits import context_window, max_output  # noqa: E402
os.environ["MODEL_LIMITS"] = '{"acme-coder": [200000, 16384]}'
try:
    import core.config as cc
    _ev = cc.env_value
    cc.env_value = lambda k, d=None: os.environ.get(k, d)
    check("MODEL_LIMITS names a model the table does not know", context_window("acme-coder-2") == 200000 and max_output("acme-coder") == 16384)
    check("…and the built-in table still answers the rest", context_window("deepseek-v4-pro") == 1_000_000)
finally:
    del os.environ["MODEL_LIMITS"]
    cc.env_value = _ev

print("\n== 6. the registry ==")
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402
gates = ("revision.keeps_keys", "revision.ids_stable", "revision.unit_layers_kept", "revision.acceptance_kept",
         "revision.declares_stranded_rows", "revision.declares_changed_rows", "contract.rules_are_behaviours")
check("every revision gate is registered and declared by Prometheus",
      all(g in REGISTRY for g in gates) and all(g in load_role("Prometheus").guardrails for g in gates),
      [g for g in gates if g not in REGISTRY or g not in load_role("Prometheus").guardrails])
check("every platform invariant is a registered guardrail", all(g in REGISTRY for g in pol.INVARIANTS),
      [g for g in pol.INVARIANTS if g not in REGISTRY])

roles.declared_project = _orig_dp

print("\n== inline write guards and DoD checks honour the project's policy too (8 Nov 2026) ==")
import core.tools.file_ops as _fo  # noqa: E402
_o = (_fo._ts_write_guard, _fo._guard_applies, _fo._infra_write_guard, _fo._python_write_guard)
try:
    _fo._guard_applies = lambda gid: True
    _fo._infra_write_guard = lambda p: None
    _fo._python_write_guard = lambda *a, **k: None
    _fo._ts_write_guard = lambda p, c: "❌ REJECTED — the new x.ts does not parse"
    os.environ.pop("OLYMPUS_POLICY_TOOL_TS_SYNTAX", None)
    check("enforce (default): the write guard refuses", "REJECTED" in str(_fo._write_guard("x.ts", "y", None)))
    os.environ["OLYMPUS_POLICY_TOOL_TS_SYNTAX"] = "advisory"
    out = _fo._write_guard("x.ts", "y", None)
    check("advisory: the write goes ahead and the refusal rides the next output as a note",
          out is None and "advisory" in _fo._advisory_note() and _fo._advisory_note() == "")
    os.environ["OLYMPUS_POLICY_TOOL_TS_SYNTAX"] = "off"
    check("off: the guard does not run", _fo._write_guard("x.ts", "y", None) is None and _fo._advisory_note() == "")
finally:
    os.environ.pop("OLYMPUS_POLICY_TOOL_TS_SYNTAX", None)
    _fo._ts_write_guard, _fo._guard_applies, _fo._infra_write_guard, _fo._python_write_guard = _o
from core.config import settings as _st  # noqa: E402
_st.CURRENT_AGENT_NAME = "Hephaestus"
import agents.hephaestus.agent as _hp  # noqa: E402
os.environ["OLYMPUS_POLICY_COMPLETION_UI_TOKENS"] = "advisory"
try:
    check("a DoD check made advisory does not refuse completion",
          _hp._dod_policed("completion.ui_tokens", "ONODE-1", ["--ink"]) == [])
    os.environ.pop("OLYMPUS_POLICY_COMPLETION_UI_TOKENS")
    check("…enforced it does", _hp._dod_policed("completion.ui_tokens", "ONODE-1", ["--ink"]) == ["--ink"])
finally:
    os.environ.pop("OLYMPUS_POLICY_COMPLETION_UI_TOKENS", None)
os.environ["OLYMPUS_POLICY_TOOL_NO_PUSH_PROTECTED"] = "off"
try:
    from core.policy import mode_for as _mf
    check("a platform invariant stays enforce whatever the policy says", _mf("tool.no_push_protected") == "enforce")
finally:
    os.environ.pop("OLYMPUS_POLICY_TOOL_NO_PUSH_PROTECTED", None)
print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
