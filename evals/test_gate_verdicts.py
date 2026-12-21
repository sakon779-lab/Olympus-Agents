# -*- coding: utf-8 -*-
"""Every review gate's verdict is recorded with the engine that reached it and the artifact it saw
(OLY-51, 21 Dec 2026). The report compares the machine half and the LLM half on the SAME artifact.

No LLM, no network, no git, no Postgres.   Run: python evals/test_gate_verdicts.py
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
STORE = tempfile.mkdtemp(prefix="gate_verdicts_")
os.environ["GATE_VERDICTS_DIR"] = STORE        # this eval's own record; never Postgres, never logs/gates
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Themis"
from core import gate_verdicts as gv  # noqa: E402

FAILURES = []
P = os.path.join(STORE, "verdicts.jsonl")


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:900])


def rows():
    return gv.load(P)


def reset():
    if os.path.exists(P):
        os.remove(P)


print("== 1. one verdict, recorded as it was reached ==")
reset()
r = gv.record("zzq-1", "gate3", "PASS", "code", check="repo-gates", artifact="diff A")
check("PASS / bool / READY read as APPROVE, anything else as REJECT; the key upper-cased, project derived",
      r["verdict"] == "APPROVE" and r["issue_key"] == "ZZQ-1" and r["project"] == "ZZQ"
      and gv.record("ZZQ-1", "gate0", False, "code")["verdict"] == "REJECT")
check("the artifact's fingerprint is stable; a dict is hashed by sorted keys",
      gv.fingerprint({"a": 1, "b": 2}) == gv.fingerprint({"b": 2, "a": 1}) and r["fingerprint"] == gv.fingerprint("diff A"))
r2 = gv.record("ZZQ-1", "gate3", "REJECT", "llm", check="judge", artifact="diff A")
r3 = gv.record("ZZQ-1", "gate3", "APPROVE", "llm", check="judge", artifact="diff B")
check("round_no = the nth distinct artifact of the card at that gate (the same diff keeps its number)",
      (r["round_no"], r2["round_no"], r3["round_no"]) == (1, 1, 2), (r["round_no"], r2["round_no"], r3["round_no"]))
check("a review function names its artifact once; a later record() without one uses it",
      (gv.seen("contract v1") or True) and gv.record("ZZQ-2", "gate1", "APPROVE", "code")["fingerprint"]
      == gv.fingerprint("contract v1"))
check("bad input never raises (a measurement must not touch the gate)",
      gv.record("ZZQ-3", "gate3", object(), "code", reasons=[object()]) is not None
      and gv.record("", "gate3", "APPROVE", "code") is None)

print("\n== 2. an eval's verdicts stay out of the project's record ==")
saved = os.environ.pop("GATE_VERDICTS_DIR")
try:
    check("run from evals/ without a store of its own → nothing written", gv._is_eval()
          and gv.record("ZZQ-9", "gate3", "APPROVE", "code") is None)
finally:
    os.environ["GATE_VERDICTS_DIR"] = saved
os.environ["GATE_VERDICTS"] = "0"
check("GATE_VERDICTS=0 → off", gv.record("ZZQ-9", "gate3", "APPROVE", "code") is None)
os.environ.pop("GATE_VERDICTS")

print("\n== 3. the report: what each engine rejects alone, on the same artifact ==")
reset()
now = time.time()
for key, art, code, llm in [("ZZQ-10", "d1", "REJECT", "REJECT"),     # both
                             ("ZZQ-11", "d2", "REJECT", "APPROVE"),    # code only
                             ("ZZQ-12", "d3", "APPROVE", "REJECT"),    # LLM only
                             ("ZZQ-13", "d4", "APPROVE", "APPROVE"),
                             ("ZZQ-14", "d5", "REJECT", "APPROVE")]:   # code only
    gv.record(key, "gate3", code, "code", check="repo-gates", artifact=art)
    gv.record(key, "gate3", llm, "llm", check="judge", artifact=art)
gv.record("ZZQ-15", "gate3", "REJECT", "llm", check="judge", artifact="d6")   # judged by one engine only
gv.record("ZZQ-16", "gate3", "REJECT", "llm", check="judge", artifact="d7")
gv.record("ZZQ-16", "gate3", "APPROVE", "llm", check="judge", artifact="d7")  # the same diff, both verdicts
gv.record("OTHER-1", "gate3", "REJECT", "code", check="repo-gates", artifact="x")
st = gv.stats("ZZQ", path=P)
g3 = st["gates"]["gate3"]
o = g3["overlap"]
check("overlap counts only artifacts BOTH engines judged", o["artifacts"] == 5, o)
check("code alone 2, LLM alone 1, both 1", (o["code_only"], o["llm_only"], o["both"]) == (2, 1, 1), o)
check("unique catch = alone / all its rejects on those artifacts (code 2/3, LLM 1/2)",
      o["code_unique_catch"] == 0.667 and o["llm_unique_catch"] == 0.5, o)
check("a flip (one engine, one artifact, both verdicts) is counted as noise", g3["flips"] == 1, g3)
check("another project is left out", "OTHER-1" not in json.dumps(st) and g3["cards"] == 7, g3)
txt = gv.format_stats(st)
check("the text report names unique catch per engine", "unique catch code 67%" in txt and "LLM 50%" in txt, txt)

print("\n== 4. Themis records each review's verdicts, the advisor's own included ==")
import agents.themis.agent as th  # noqa: E402
_o = (th.get_design_contract, th._fetch_test_cases, th._validate_saved_csv, th._validate_amend_scope, th._judge,
      th._code_rules_gate)
reset()
try:
    th.get_design_contract = lambda key: {"ticket": key, "error_contract": [], "business_rules": ["r"]}
    th._fetch_test_cases = lambda key: [{"id": "TC-001", "title": "x"}, {"id": "TC-002", "title": "y"},
                                        {"id": "TC-003", "title": "z"}]
    th._validate_saved_csv = lambda key, c=None: ([], [])
    th._validate_amend_scope = lambda key, c: []
    th._judge = lambda skill, ctx: {"verdict": "REJECT", "gaps": ["coverage remark"], "summary": "x"}
    res = th.review_tests("ZZQ-20")
    got = [r for r in rows() if r["issue_key"] == "ZZQ-20"]
    check("gate 2: the machine's APPROVE (blocking) and the advisor's REJECT (not blocking), same artifact",
          [(r["gate"], r["engine"], r["verdict"], r["blocking"]) for r in got]
          == [("gate2", "code", "APPROVE", True), ("gate2", "llm", "REJECT", False)]
          and got[0]["fingerprint"] == got[1]["fingerprint"] is not None, got)
    check("...the result is what it was (approved), with no private key left in it",
          res["approved"] and "_advice" not in res and res.get("advisory") == ["coverage remark"], res)
    th._code_rules_gate = lambda contract, workspace=None: (False, [], [])
    th._judge = lambda skill, ctx: {"verdict": "REJECT", "gaps": ["missing E2"], "summary": "no"}
    res = th.review_code("ZZQ-21", "diff --git a/src/x.ts b/src/x.ts\n+x")
    got = [r for r in rows() if r["issue_key"] == "ZZQ-21"]
    check("gate 3: the LLM reviewer's verdict is engine llm, check judge, blocking, on the diff",
          len(got) == 1 and (got[0]["gate"], got[0]["engine"], got[0]["check"], got[0]["verdict"]) ==
          ("gate3", "llm", "judge", "REJECT") and got[0]["fingerprint"] == gv.fingerprint(
              "diff --git a/src/x.ts b/src/x.ts\n+x"), got)
    check("...and the verdict handed back is unchanged", res["verdict"] == "REJECT" and res["engine"] == "llm")
    th._code_rules_gate = lambda contract, workspace=None: (True, ["MISSING 'pass not found'"], [])
    th.review_code("ZZQ-22", "diff --git a/src/y.ts b/src/y.ts\n+y")
    got = [r for r in rows() if r["issue_key"] == "ZZQ-22"]
    check("gate 3: a rules-as-code reject is engine code (the LLM never ran)",
          [(r["engine"], r["verdict"]) for r in got] == [("code", "REJECT")] and got[0]["check"].startswith("rules-as-code"), got)
finally:
    (th.get_design_contract, th._fetch_test_cases, th._validate_saved_csv, th._validate_amend_scope, th._judge,
     th._code_rules_gate) = _o

print("\n== 5. the chain's gate 3 records the repo gates' verdict on the same diff ==")
import a2a.choreography as ch  # noqa: E402
import core.tools.repo_gates as rg  # noqa: E402
_c = (th.advance_card, rg.run_repo_gates, th.review_code)
reset()
try:
    th.advance_card = lambda key, stage: {}
    rg.run_repo_gates = lambda ws: {"ok": False, "declared": True,
                                    "results": [{"name": "vitest", "status": "failed", "output": "1 failed"},
                                                {"name": "tsc", "status": "passed", "output": ""}]}
    th.review_code = lambda key, diff: {"verdict": "APPROVE", "approved": True, "gaps": [], "summary": "ok"}
    out = ch.on_code_ready_review({"payload": {"issue_key": "ZZQ-30", "diff": "diff --git a/z b/z", "mode": "advisory"}})
    got = [r for r in rows() if r["issue_key"] == "ZZQ-30"]
    check("repo gates FAILED → a code REJECT naming the failed gate, fingerprint of the diff",
          len(got) == 1 and (got[0]["engine"], got[0]["check"], got[0]["verdict"]) == ("code", "repo-gates", "REJECT")
          and got[0]["reasons"] == ["vitest"] and got[0]["fingerprint"] == gv.fingerprint("diff --git a/z b/z"), got)
    check("...and the chain's decision is unchanged (repo gates still a hard reject)",
          out and out[0]["payload"]["verdict"] == "REJECT", out)
finally:
    th.advance_card, rg.run_repo_gates, th.review_code = _c

print("\n== 6. history from logs/themis ==")
logs = tempfile.mkdtemp(prefix="themis_logs_")
with open(os.path.join(logs, "themis_ZZQ-40_20261101-100000_design.log"), "w", encoding="utf-8") as f:
    f.write("2026-11-01 10:00:01,000 - INFO - [Themis] Themis[design] APPROVE: structure + rules-as-code verified; "
            "advisory: thin | gaps=[]\n2026-11-01 10:00:01,001 - INFO - [Themis] Themis[design] advisory "
            "(non-blocking): ['missing edge']\n")
with open(os.path.join(logs, "themis_ZZQ-41_20261101-110000_code.log"), "w", encoding="utf-8") as f:
    f.write("2026-11-01 11:00:00,000 - INFO - [Themis] Themis[code] REJECT: rules-as-code: contract literals missing "
            "from the code | gaps=['x']\n2026-11-01 11:05:00,000 - INFO - [Themis] Themis[code] APPROVE: llm ok | gaps=[]\n")
reset()
print("  " + gv.backfill(logs, path=P))
got = rows()
check("a machine APPROVE at gate 1 + an advisory line → code APPROVE + LLM advisor REJECT (not blocking)",
      [(r["gate"], r["engine"], r["verdict"], r["blocking"]) for r in got if r["issue_key"] == "ZZQ-40"]
      == [("gate1", "code", "APPROVE", True), ("gate1", "llm", "REJECT", False)], got)
check("gate 3: the machine's own summary → code; any other words → the LLM judge",
      [(r["engine"], r["verdict"]) for r in got if r["issue_key"] == "ZZQ-41"] == [("code", "REJECT"), ("llm", "APPROVE")])
check("every backfilled row says so, with its source log", all(r["backfilled"] and r["source"] for r in got))
check("idempotent: a log already read is skipped", gv.backfill(logs, path=P).startswith("backfill: 0 verdict"))

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
