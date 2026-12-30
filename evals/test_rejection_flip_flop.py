# -*- coding: utf-8 -*-
"""OLY-60: two checks that refuse each other's fix stop the round; a Themis reviewer reads the whole contract.

1. ONODE-102 (26 Dec 2026): Prometheus's saves were refused seven times — the additive schema gate refused
   its FOREIGN KEY, the declared-keys gate refused the contract without it — and the identical-rejection
   counter never passed 1, because no two rejections in a row were the same. `_flip_flop` counts the
   alternating suffix; at 4 the designer is told to stop or report BLOCKED naming both, at 6 the round
   is stopped. Driven through the REAL Prometheus loop with a scripted model and a scripted save.
2. Gate 1 cut the contract at 6,000 characters and gate 3 (the reviewer that DECIDES) at 4,000; every
   delivered ONODE contract is longer (median 12,462). `_contract_text` gives the whole contract up to
   THEMIS_CONTRACT_CAP and says so when the pipeline cuts it.
No LLM, no git, no Jira.
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="flipflop_")
os.environ["RECORD_HISTORY"] = "0"
os.environ["LESSONS"] = "0"
os.environ["LESSONS_WORKED"] = "0"

from core.config import settings  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{str(detail)[:300]}]" if not cond else ""))
    if not cond:
        FAILURES.append(name)


settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pa  # noqa: E402

print("== 1. the alternating suffix ==")
for seq, want in [("ABAB", 4), ("ABABAB", 6), ("CABAB", 4), ("AABAB", 4), ("ABA", 0), ("AAAA", 0),
                  ("ABCA", 0), ("ABCABC", 0), ("ABABA", 5)]:
    check(f"{seq} -> {want}", pa._flip_flop(list(seq)) == want, pa._flip_flop(list(seq)))
check("only the last MAX_IDENTICAL_REJECTIONS are read",
      pa._flip_flop(list("ABABABABAB")) == pa.MAX_IDENTICAL_REJECTIONS)
check("the stop message quotes both rejections",
      "Rejection A: x" in pa._stopped_on_flip_flop(4, ["x", "y", "x", "y"])
      and "Rejection B: y" in pa._stopped_on_flip_flop(4, ["x", "y", "x", "y"]))

print("\n== 2. the real loop: schema gate vs declared-keys gate, back and forth ==")
REJ_A = ("❌ Contract REJECTED — 1 problem(s) across 1 check(s). The contract was NOT saved.\n"
         "── Schema ──\n  - schema_changes: NOT additive. Offending: ALTER TABLE c ADD CONSTRAINT c_fk FOREIGN KEY …")
REJ_B = ("❌ Contract REJECTED — 1 problem(s) across 1 check(s). The contract was NOT saved.\n"
         "── A foreign key the rules declare that no statement creates ──\n  - business_rules[4] declares a foreign key …")
SAVE = 'Here is the contract.\n```json\n{"ticket": "FF-1", "summary": "s"}\n```\n{"action": "save_design_contract", "args": {"issue_key": "FF-1", "content": "LAST_CODE_BLOCK"}}'
replies, saves, seen = [], [], []


def fake_llm(history, **kw):
    seen.append(history[-1]["content"] if history else "")
    replies.append(1)
    return SAVE


def fake_tool(action, args):
    if action != "save_design_contract":
        return {"success": True, "output": f"ok {action}"}
    saves.append(1)
    return {"success": False, "output": REJ_A if len(saves) % 2 else REJ_B}


pa.query_qwen_with_retry = fake_llm
pa.execute_tool_dynamic = fake_tool
res = pa.run_prometheus_task("Design the technical Design Contract for Jira Ticket: FF-1", job_id="ff_flip", max_steps=20)
check("the round stops at the 6th alternating rejection, not max_steps", len(saves) == pa.MAX_IDENTICAL_REJECTIONS,
      f"{len(saves)} saves, result {str(res)[:200]}")
check("…as a BLOCKED verdict naming both checks", str(res).startswith("❌ BLOCKED — two checks refused each other")
      and "NOT additive" in str(res) and "foreign key the rules declare" in str(res), res)
told = [m for m in seen if "ALTERNATE BETWEEN TWO CHECKS" in str(m)]
check("the designer was told to stop or report from the 4th rejection on", len(told) >= 1
      and "BLOCKED: two checks refuse each other" in told[0], len(told))

print("\n== 3. identical rejections still stop as before ==")
saves.clear(); seen.clear()
pa.execute_tool_dynamic = lambda action, args: (saves.append(1), {"success": False, "output": REJ_A})[1] \
    if action == "save_design_contract" else {"success": True, "output": "ok"}
res = pa.run_prometheus_task("Design the technical Design Contract for Jira Ticket: FF-2", job_id="ff_same", max_steps=20)
check("six identical rejections stop the round", len(saves) == 6 and str(res).startswith("❌ BLOCKED — the save was rejected"),
      f"{len(saves)} {str(res)[:120]}")
check("…and no flip-flop note on identical rejections", not any("ALTERNATE" in str(m) for m in seen))

print("\n== 4. a Themis reviewer reads the whole contract ==")
import agents.themis.agent as th  # noqa: E402
big = {"ticket": "FF-3", "business_rules": [f"B{i}: rule number {i} " + "x" * 200 for i in range(80)]}
text = th._contract_text(big)
import json  # noqa: E402
full = json.dumps(big, ensure_ascii=False)
check("a 17k-character contract is shown whole (the old caps were 6,000 / 4,000)",
      len(full) > 12000 and text == full, len(full))
old_cap = settings.THEMIS_CONTRACT_CAP
settings.THEMIS_CONTRACT_CAP = 5000
try:
    cut = th._contract_text(big)
    check("past the cap the cut is the pipeline's, said so", cut.startswith(full[:5000])
          and "do not report it as truncated" in cut and f"{len(full):,}" in cut, cut[-200:])
finally:
    settings.THEMIS_CONTRACT_CAP = old_cap
src = open(th.__file__, encoding="utf-8").read()
check("no Themis prompt slices the contract by hand any more",
      "ensure_ascii=False)[:6000]" not in src and "ensure_ascii=False)[:4000]" not in src
      and src.count("_contract_text(contract)") >= 2)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("✅ all flip-flop / contract-view checks passed")
