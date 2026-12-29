# -*- coding: utf-8 -*-
"""OLY-58: the developer is not started again on a contract his last finished round delivered.

ONODE-106 (29 Dec 2026): every Athena-only revision (a gate-2 rejection, a person's --why on the test
design) ends in testcsv.approved, whose second handler starts Hephaestus. One such round ran him for
nothing (gate 3 re-approved an unchanged diff); another ran him on a branch that had merged, 52 steps,
"no code written". The chain now remembers the contract fingerprint of his last FINISHED round and
skips him while it is unchanged and no app defect waits for him. No LLM, no git, no Jira.
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["A2A_CHOREOGRAPHY"] = "off"
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"
import a2a.choreography as ch  # noqa: E402
import agents.hephaestus.agent as hp  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


CONTRACT = {"ticket": "ZZD-106", "summary": "v1", "business_rules": ["B1: x"]}
RUNS = []
MERGED = {"v": False}
_saved = (ac.get_design_contract, hp.run_hephaestus_task, ch._card_code_merged, ch._run_resuming,
          ch._maintenance_only, ch._measurement_only, ch._hephaestus_diff, ch._take_csv_only)
try:
    ac.get_design_contract = lambda key: dict(CONTRACT)
    ch._card_code_merged = lambda key: MERGED["v"]
    ch._run_resuming = lambda fn, task, who, key: (RUNS.append(task), "✅ MISSION ACCOMPLISHED. PR opened")[1]
    ch._maintenance_only = lambda key: False
    ch._measurement_only = lambda key: False
    ch._take_csv_only = lambda key: False
    ch._hephaestus_diff = lambda key: "diff --git a/src/x.ts b/src/x.ts"
    settings_mode = settings.gate3_mode_for
    ev = {"payload": {"issue_key": "ZZD-106"}}

    print("== 1. first round runs and is remembered ==")
    ch.on_design_approved_hephaestus(ev)
    check("no record yet -> the developer runs", len(RUNS) == 1)
    check("…and the contract he delivered is recorded", ch._dev_round_current("ZZD-106"))

    print("\n== 2. an Athena-only revision on the same contract ==")
    out = ch.on_design_approved_hephaestus(ev)
    check("same contract, PR still open -> no developer round, nothing emitted", len(RUNS) == 1 and out == [], out)
    MERGED["v"] = True
    out = ch.on_design_approved_hephaestus(ev)
    check("same contract, code merged -> no developer round, straight on to deploy/QA",
          len(RUNS) == 1 and [e["type"] for e in out] == ["code.merged"]
          and out[0]["payload"].get("already_merged"), out)

    print("\n== 3. what still starts him ==")
    ch._APP_DEFECTS["ZZD-106"] = ["TC-003 fails"]
    ch.on_design_approved_hephaestus(ev)
    check("an app defect waiting for him -> he runs", len(RUNS) == 2 and "TC-003" in RUNS[-1])
    CONTRACT["summary"] = "v2 — a revision"
    ch.on_design_approved_hephaestus(ev)
    check("a revised contract -> he runs", len(RUNS) == 3)
    os.environ["HEPHAESTUS_SKIP_SAME_CONTRACT"] = "0"
    ch.on_design_approved_hephaestus(ev)
    check("HEPHAESTUS_SKIP_SAME_CONTRACT=0 -> he always runs", len(RUNS) == 4)
    os.environ.pop("HEPHAESTUS_SKIP_SAME_CONTRACT")

    print("\n== 4. a round that did not finish is not remembered ==")
    CONTRACT["summary"] = "v3"
    ch._run_resuming = lambda fn, task, who, key: (RUNS.append(task), "❌ FAILED: 52 of 75 steps, no code written.")[1]
    ch.on_design_approved_hephaestus(ev)
    ch.on_design_approved_hephaestus(ev)
    check("a failed round leaves no record -> the next approval runs him again", len(RUNS) == 6)
    ac.get_design_contract = lambda key: None
    check("contract unreadable -> unknown -> he runs", not ch._dev_round_current("ZZD-106"))
finally:
    (ac.get_design_contract, hp.run_hephaestus_task, ch._card_code_merged, ch._run_resuming,
     ch._maintenance_only, ch._measurement_only, ch._hephaestus_diff, ch._take_csv_only) = _saved
    ch._APP_DEFECTS.pop("ZZD-106", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
