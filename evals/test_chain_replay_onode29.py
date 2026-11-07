# -*- coding: utf-8 -*-
"""Replay of a real day through the gates — ONODE-29, 7 Nov 2026, sixteen chain rounds.

The gates built that day were each proven with stubs, and each still let the next failure
through, because the failures lived BETWEEN gates on real files: a revision that re-ordered the
rules, a CSV re-typed to add one row, a report the gate's text truncated. This eval replays the
day's REAL artifacts — every version of the ONODE-29 design contract (8, from the project's git
history), the delivered and amended QA CSVs, the QA compose before and after the fix, and a real
Playwright report — through the gates as they are now, and asserts the verdicts we know to be
right. A gate changed tomorrow that would have judged this history differently goes red here.

Every later incident adds a case to this file (the "incident → rule → replay" ritual).
Fixtures: evals/fixtures/onode29/. No LLM, no network, no git. Run: python evals/test_chain_replay_onode29.py
"""
import csv
import glob
import io
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "onode29")

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Prometheus"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


def rows_of(name):
    with io.open(os.path.join(FX, "csv", name), encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def text_of(name):
    with io.open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


VERSIONS = [json.load(open(p, encoding="utf-8")) for p in sorted(glob.glob(os.path.join(FX, "contracts", "v*.json")))]
check("fixtures: the 8 published versions of the ONODE-29 contract are here", len(VERSIONS) == 8, len(VERSIONS))

import agents.prometheus.agent as pr  # noqa: E402
import core.tools.apollo_client as apc  # noqa: E402
import core.artifact_diff as ad  # noqa: E402
from core.test_obligations import acceptance_review, obligations  # noqa: E402

print("\n== 1. Prometheus: every revision of the day would have been refused, the last one passes ==")
ROWS25 = rows_of("ONODE-29.before.csv")
_orig = (apc.get_design_contract, ad.delivered_rows)
ad.delivered_rows = lambda ws, rel: (ROWS25, True)
GATES = {"ids": pr._check_ids_stable, "acceptance": pr._check_acceptance_kept, "unit": pr._check_unit_layers_kept,
         "stranded": pr._check_layers_vs_delivered, "drops": pr._check_revision_drops}
try:
    verdicts = []
    for i in range(1, len(VERSIONS)):
        published, revision = VERSIONS[i - 1], dict(VERSIONS[i], ticket="ONODE-29")
        apc.get_design_contract = lambda k, _p=published: _p
        hit = {g: fn(revision) for g, fn in GATES.items()}
        verdicts.append({g: bool(v) for g, v in hit.items()})
    names = [f"v{i}->v{i + 1}" for i in range(1, len(VERSIONS))]
    for n, v in zip(names, verdicts):
        print(f"      {n}: " + ", ".join(g for g, hit in v.items() if hit) or "clean")
    check("v1→v2 (the cross-card revision for an environment red): rules dropped (ids) and unit layers lost",
          verdicts[0]["ids"] and verdicts[0]["unit"])
    check("v3→v4 (everything moved to unit): the acceptance layer emptied, a delivered row stranded",
          verdicts[2]["acceptance"] and verdicts[2]["stranded"])
    check("v6→v7 (B8/B10/B13 added, E12/E13/X* dropped): unit layers lost", verdicts[5]["unit"] and not verdicts[5]["ids"])
    check("every revision before the last trips at least one gate", all(any(v.values()) for v in verdicts[:-1]))
    check("the last revision (v8, layers restored entry by entry, ids in place) passes all five gates",
          not any(verdicts[-1].values()), verdicts[-1])
finally:
    apc.get_design_contract, ad.delivered_rows = _orig

print("\n== 2. the cross-card amendments, judged as deltas against what was delivered ==")
from core.amend_scope import allowed_cases, cross_cards  # noqa: E402
from core.artifact_diff import check_amend_scope, diff_by_key, rows_by_case_id  # noqa: E402
import agents.athena.agent as at  # noqa: E402
V6 = VERSIONS[5]
check("v6 declares exactly the rows the masking and the binding broke",
      cross_cards(V6) == {"ONODE-12": ["TC-018"], "ONODE-16": ["TC-014", "TC-016"]}, cross_cards(V6))
d16 = diff_by_key(rows_by_case_id(at._without_covers(rows_of("ONODE-16.before.csv"))),
                  rows_by_case_id(at._without_covers(rows_of("ONODE-16.amended.csv"))))
check("ONODE-16: Athena's amendment changed TC-014 and TC-016 and nothing else", sorted(d16["modified"]) == ["TC-014", "TC-016"] and not d16["added"] and not d16["removed"], d16)
allowed16 = allowed_cases("ONODE-16", "ONODE-29", lambda k: V6 if k == "ONODE-29" else {})
check("…in scope under v6, out of scope without the declaration",
      check_amend_scope(d16, allowed16) == [] and len(check_amend_scope(d16, set())) == 2)
d12 = diff_by_key(rows_by_case_id(at._without_covers(rows_of("ONODE-12.before.csv"))),
                  rows_by_case_id(at._without_covers(rows_of("ONODE-12.main.csv"))))
check("ONODE-12: only TC-018 changed (a per-test txn_id instead of the constant 'txn_1')",
      d12["modified"] == ["TC-018"] and "txn-<dynamic_id>" in next(r["PreRequisites"] for r in rows_of("ONODE-12.main.csv") if r["CaseID"] == "TC-018"), d12)

print("\n== 3. a partial amendment reproduces the delivered file around the one row ==")
_dr = ad.delivered_rows
ad.delivered_rows = lambda ws, rel: (rows_of("ONODE-12.before.csv"), True) if rel.endswith("ONODE-12.csv") else ([], False)
try:
    new_row = next(r for r in rows_of("ONODE-12.main.csv") if r["CaseID"] == "TC-018")
    merged, note = at._merge_partial_amendment("ONODE-12.csv", [dict(new_row)])
    final = rows_of("ONODE-12.main.csv")
    check("one row sent → the merged file equals what was delivered after the amendment, row for row",
          [r["CaseID"] for r in merged] == [r["CaseID"] for r in final]
          and all(m.get("PreRequisites") == f.get("PreRequisites") for m, f in zip(merged, final)) and "TC-018" in note, note)
finally:
    ad.delivered_rows = _dr

print("\n== 4. the Playwright report: two reds in a declared card are this round's work, not RED ELSEWHERE ==")
from core.amend_scope import environment_red, failing_count, failures_from_report, red_in_other_cards  # noqa: E402
fl = failures_from_report(os.path.join(FX, "reports", "regression_12-13.json"))
check("the real report after the masking merge: exactly ONODE-16's TC-014 and TC-016 failed",
      len(fl) == 2 and all("ONODE-16.spec.ts" in x for x in fl) and any("TC-014" in x for x in fl) and any("TC-016" in x for x in fl), fl)
section = f"Repo gates: FAILED\n- e2e: failed\nFailing tests ({len(fl)}, from the JSON report; the gate's text above is truncated):\n" + "\n".join(f"  {x}" for x in fl)
every = red_in_other_cards(section, "ONODE-29", ())
check("read as the chain reads it: {ONODE-16: [TC-014, TC-016]}, not the environment",
      every == {"ONODE-16": ["TC-014", "TC-016"]} and environment_red(every, failing_count(section)) == "")
import core.guard_hooks as gh  # noqa: E402
from core.guard_runtime import GuardCtx, Note  # noqa: E402
import core.agent_context as ac  # noqa: E402
_o4 = (gh._branch_changed_files, ac._issue_key, apc.get_design_contract)
gh._branch_changed_files = lambda: ["tests/node_demo/ONODE-29.spec.ts"]
apc.get_design_contract = lambda k: V6 if k == "ONODE-29" else {}
try:
    ac.set_issue_key("ONODE-29")
    st = {"written": ["tests/node_demo/ONODE-29.spec.ts"]}
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {}, {"output": section}))
    check("with v6 published, the hook tells Artemis those two tests are HERS to amend; no automatic revision",
          isinstance(out, Note) and "YOURS to amend" in out.text and st["red_elsewhere"] == {} and not st.get("env_red"), (out, st))
    wide = "Repo gates: FAILED\n- e2e: failed\nFailing tests (146, from the JSON report; the gate's text above is truncated):\n" + "\n".join(
        f"  ONODE-{k}.spec.ts:{10 + k}:7 › ONODE-{k} › TC-00{k % 9 + 1} x" for k in (2, 4, 6, 8, 10, 12, 15, 16, 23))
    out = gh.tests_must_pass_after(GuardCtx("Artemis", "run_project_checks", {}, "playwright", st, {}, {"output": wide}))
    check("the morning's shape (146 tests, 9 cards, the lifted limiter): ENVIRONMENT RED, nobody's amendment",
          isinstance(out, Note) and "ENVIRONMENT RED" in out.text and st["red_elsewhere"] == {}, out)
finally:
    gh._branch_changed_files, apc.get_design_contract = _o4[0], _o4[2]
    ac.set_issue_key(_o4[1])

print("\n== 5. Hermes: the contract's QA-isolation claim against the compose, before and after the infra PR ==")
import agents.hermes.agent as hm  # noqa: E402
import tempfile  # noqa: E402
tmpd = tempfile.mkdtemp(prefix="onode29_")
for name in ("compose_before.yml", "compose_after.yml"):
    with open(os.path.join(tmpd, name), "w", encoding="utf-8") as f:
        f.write(text_of(name))
V2 = VERSIONS[1]
g = hm._qa_isolation_gaps(V2, os.path.join(tmpd, "compose_before.yml"))
check("before node-demo PR #34: the claimed PASSES_RATE_LIMIT_MAX is not set — the deploy halts",
      len(g) == 1 and g[0].startswith("PASSES_RATE_LIMIT_MAX=1000000"), g)
check("after it: the claim holds", hm._qa_isolation_gaps(V2, os.path.join(tmpd, "compose_after.yml")) == [])

print("\n== 6. the smoke and the oracle on the first published version ==")
V1 = VERSIONS[0]
names = hm._declared_success_names(V1, "POST", "/passes")
check("the success spec declares `status`, not the oracle's `status_field`", names and "status" in names and "status_field" not in names, names)
happy = next(w for w in V1["worked_examples"] if hm._is_happy_example(w))


class _R:
    def __init__(self, p):
        self._p = p

    def json(self):
        return self._p


check("a 2xx body with the declared fields is not failed for the oracle's name",
      hm._missing_success_fields(happy, None, _R({"id": 1, "vehicle": "car", "months": 1, "plate": "V1", "price": 1500,
                                                   "currency": "THB", "txn_id": "t", "status": "ACTIVE"}), names) == [])
from core.rules_sandbox import lookup_table_oracle  # noqa: E402
check("the oracle that was refused ten times for `months > 12` is not a lookup table", lookup_table_oracle(V1) is None)

print("\n== 7. the final CSV covers every acceptance obligation of the final contract ==")
V8 = VERSIONS[-1]
final_rows = rows_of("ONODE-29.main.csv")
r = acceptance_review(V8, {x["CaseID"]: x.get("Covers", "") for x in final_rows}, exempt=[])
check("29 rows, no acceptance id uncovered, no unit-only row", len(final_rows) == 29 and r["missing"] == [] and r["unit_only"] == [], (len(final_rows), [o.id for o in r["missing"]], r["unit_only"]))
r7 = acceptance_review(VERSIONS[6], {x["CaseID"]: x.get("Covers", "") for x in final_rows}, exempt=[])
check("…and under v7 (unit entries dropped) the same CSV would be asked for E13 and the edge cases — why the gate exists",
      any(o.id == "E13" for o in r7["missing"]), [o.id for o in r7["missing"]])

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
