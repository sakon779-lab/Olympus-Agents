# -*- coding: utf-8 -*-
"""Which guardrail refused, recorded by id; which ones have gone quiet (OLY-52, 21 Dec 2026).

No LLM, no network, no git.   Run: python evals/test_guard_fires.py
"""
import os
import re
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
STORE = tempfile.mkdtemp(prefix="guard_fires_")
os.environ["GUARD_FIRES_DIR"] = STORE          # this eval's own record, never logs/lessons
os.environ["GATE_VERDICTS_DIR"] = STORE
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Athena"
from core import guard_fires as gf  # noqa: E402
from core.guardrails import REGISTRY  # noqa: E402

FAILURES = []
P = os.path.join(STORE, "guard_fires.jsonl")


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:900])


def reset():
    if os.path.exists(P):
        os.remove(P)


def gids():
    return [(r["gid"], r["outcome"]) for r in gf.load(P)]


print("== 1. a refusal is one row, by id ==")
reset()
check("fired() writes the id, the outcome, the agent and the card's project",
      gf.fired("tool.amend_scope", "block", key="zzq-1") and gf.load(P)[0]["project"] == "ZZQ"
      and gf.load(P)[0]["agent"] == "Athena")
check("never raises; an empty id writes nothing", gf.fired("", "block") is False and len(gf.load(P)) == 1)
saved = os.environ.pop("GUARD_FIRES_DIR")
try:
    check("an eval without a record of its own writes nothing", gf.fired("tool.amend_scope") is False)
finally:
    os.environ["GUARD_FIRES_DIR"] = saved
os.environ["GUARD_FIRES"] = "0"
check("GUARD_FIRES=0 → off", gf.fired("tool.amend_scope") is False)
os.environ.pop("GUARD_FIRES")

print("\n== 2. the choke points record what they refuse ==")
from core import guard_runtime  # noqa: E402
reset()
out = guard_runtime.run_tool("Athena", "git_push_force_everything", {}, lambda a, k: {"success": True, "output": "ran"})
check("a hook-based Block (runtime.role_tools) is recorded as a block",
      out.get("blocked") and ("runtime.role_tools", "block") in gids(), (out, gids()))
from core.tools import file_ops  # noqa: E402
reset()
file_ops._policed("tool.infra_files", lambda: "❌ refused")
file_ops._policed("tool.ts_syntax", lambda: None)
check("a write guard that refuses is recorded; one that passes is not", gids() == [("tool.infra_files", "block")], gids())
os.environ["OLYMPUS_POLICY_TOOL_INFRA_FILES"] = "advisory"
reset()
file_ops._policed("tool.infra_files", lambda: "❌ refused")
file_ops._ADVISORY.clear()
check("…under an advisory policy it is recorded as advisory", gids() == [("tool.infra_files", "advisory")], gids())
os.environ["OLYMPUS_POLICY_TOOL_INFRA_FILES"] = "off"
reset()
file_ops._policed("tool.infra_files", lambda: "❌ refused")
check("…and turned off, nothing ran, nothing is recorded", gids() == [], gids())
os.environ.pop("OLYMPUS_POLICY_TOOL_INFRA_FILES")
settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pm  # noqa: E402
reset()
adv = []
got = pm._policy_gate("contract.schema_versioned", lambda c: ["no rollback"], {"ticket": "ZZQ-3"}, adv)
check("Prometheus's contract gate: the refusal stands and is recorded with the card",
      got == ["no rollback"] and gf.load(P)[0]["gid"] == "contract.schema_versioned"
      and gf.load(P)[0]["card"] == "ZZQ-3", gf.load(P))
settings.CURRENT_AGENT_NAME = "Hephaestus"
import agents.hephaestus.agent as hp  # noqa: E402
reset()
hp._dod_policed("completion.ui_tokens", "ZZQ-4", ["--accent"])
hp._fired("completion.pr_required", "❌ no PR")
hp._fired("completion.mutants_killed", None)
check("Hephaestus's Definition of Done: each refusal under its id, a pass is not",
      gids() == [("completion.ui_tokens", "block"), ("completion.pr_required", "block")], gids())

print("\n== 3. every id the code records is a registered guardrail ==")
src = []
for pat in ("core/**/*.py", "agents/**/*.py", "a2a/*.py"):
    for p in __import__("glob").glob(os.path.join(ROOT, pat), recursive=True):
        src.append(open(p, encoding="utf-8").read())
called = set(gf._CALL_IDS.findall("\n".join(src)))
literal = set(re.findall(r"\bfired\(\s*\"([a-z]+\.[a-z_]+)\"", "\n".join(src)))
check("no choke point names an id the registry does not have", not (called | literal) - set(REGISTRY),
      sorted((called | literal) - set(REGISTRY)))
m = gf.measured(ROOT)
check("measured = hook guards + choke-point ids + Themis's reviews (>= 45 of the registry)",
      len(m) >= 45 and {"runtime.role_tools", "tool.infra_files", "review.code", "artifact.test_rows"} <= m, len(m))

print("\n== 4. the report: firing · dormant · too early · invariants · not measured ==")
reset()
now = time.time()
meas = {"tool.amend_scope", "tool.infra_files", "artifact.test_rows", "runtime.role_tools"}
with open(P, "w", encoding="utf-8") as f:
    import json
    for ts, gid, card in [(now - 40 * 86400, "tool.infra_files", "ZZQ-1"),   # the record began 40 days ago
                          (now - 3 * 86400, "tool.amend_scope", "ZZQ-2"),
                          (now - 2 * 86400, "tool.amend_scope", "ZZQ-3")]:
        f.write(json.dumps({"ts": ts, "gid": gid, "outcome": "block", "card": card}) + "\n")
rep = gf.report(days=30, now=now, path=P, measured_ids=meas)
check("firing: refusals inside the window, counted by card",
      [(r["id"], r["block"], r["cards"]) for r in rep["firing"]] == [("tool.amend_scope", 2, 2)], rep["firing"])
check("dormant: measured, quiet in the window, and the record covers the window",
      {r["id"] for r in rep["dormant"]} == {"tool.infra_files", "artifact.test_rows"}, rep["dormant"])
check("a platform invariant that is quiet is insurance, never dormant",
      [r["id"] for r in rep["invariants_quiet"]] == ["runtime.role_tools"], rep["invariants_quiet"])
check("everything else is 'not measured', never called dormant",
      len(rep["not_measured"]) == len(REGISTRY) - 4)
young = gf.report(days=60, now=now, path=P, measured_ids=meas)
check("a record younger than the window calls nothing dormant",
      not young["dormant"] and {r["id"] for r in young["too_early"]} == {"artifact.test_rows"}
      and "nothing can be called dormant yet" in gf.format_report(young))
txt = gf.format_report(rep)
check("the text names each dormant guardrail with the incident that made it",
      "dormant — measured" in txt and REGISTRY["tool.infra_files"].why[:40] in txt, txt[:800])

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
