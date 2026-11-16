# -*- coding: utf-8 -*-
"""Obligation ids travel with their text; a revision is a patch (7 Nov 2026).

  1. obligations(): positional ids for a legacy contract; the `obligation_ids` map when present
  2. assign_ids(): a first version gets positional ids written out; a revision carries ids by text
     (exact, then closest), re-ordering and inserting re-label nothing, a new item gets the next
     free number, a removed item is retired and its number never re-used; id_of() for consumers
  3. the day's real history: ONODE-29's eight versions assigned in sequence — the masking rule keeps
     ONE id from the version that introduced it to the last
  4. _apply_revision(): set (test_layers entry by entry), append, replace by id, retire; refusals
  5. revise_design_contract runs the patch through save_design_contract's gates (stubbed save)
  6. consumers: Athena's env-gated exemption and unit-only errors by id; Ares's brief; the
     ids-stable gate treats a retired id as retired, not missing; delta_errors
  7. the registries: the tool on the role, the incident file names real guardrails

No LLM, no network, no git. Run: python evals/test_contract_ids_and_patch.py
"""
import glob
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
import tempfile  # noqa: E402
os.environ.setdefault("CHECKPOINT_DIR", tempfile.mkdtemp(prefix="ids_patch_"))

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


from core.test_obligations import assign_ids, id_of, obligations  # noqa: E402

print("== 1. obligations(): positional, or the map ==")
C = {"error_contract": [{"status": 400, "condition": "a", "body": {"detail": "x"}}, {"status": 402, "condition": "b", "body": {"detail": "y"}}],
     "business_rules": ["the price is rate times months", "the limiter allows thirty per minute", "reconciliation masks the txn id"], "edge_cases": ["edge"], "worked_examples": [{"input": {"a": 1}, "expected": {"b": 2}}]}
check("a legacy contract: E1 E2 B1 B2 B3 X1 W1", [o.id for o in obligations(C)] == ["W1", "E1", "E2", "X1", "B1", "B2", "B3"])
CM = dict(C, obligation_ids={"business_rules": ["B3", "B1", "B7"], "error_contract": ["E2", "E1"]})
check("with a map: the listed ids, position no longer matters; lists without a map stay positional",
      [o.id for o in obligations(CM) if o.kind == "B"] == ["B3", "B1", "B7"] and [o.id for o in obligations(CM) if o.kind == "E"] == ["E2", "E1"]
      and [o.id for o in obligations(CM) if o.kind == "X"] == ["X1"])
check("a map of the wrong length is ignored (positional)", [o.id for o in obligations(dict(C, obligation_ids={"business_rules": ["B9"]})) if o.kind == "B"] == ["B1", "B2", "B3"])
check("test_layers follows the id, not the position", [o.layer for o in obligations(dict(CM, test_layers={"B7": "unit"})) if o.kind == "B"] == ["acceptance", "acceptance", "unit"])
check("id_of()", id_of(CM, "business_rules", 2) == "B7" and id_of(C, "error_contract", 1) == "E2" and id_of(C, "nope", 0) == "")

print("\n== 2. assign_ids() ==")
v1, rep = assign_ids(C, None)
check("a first version: positional ids, written out", v1["obligation_ids"]["business_rules"] == ["B1", "B2", "B3"] and rep == {"carried": 0, "new": ["W1", "E1", "E2", "X1", "B1", "B2", "B3"], "retired": []}, rep)
v2 = dict(v1, business_rules=["reconciliation masks the txn id", "NEW rule: audit every 409", "the price is rate times months (an integer, THB)", "the limiter allows thirty per minute"])
v2, rep = assign_ids(v2, v1)
check("a revision that re-orders, inserts and rewords: ids follow the text; the new rule is B4",
      v2["obligation_ids"]["business_rules"] == ["B3", "B4", "B1", "B2"] and rep["new"] == ["B4"] and rep["carried"] == 7, (v2["obligation_ids"], rep))
check("…so test_layers {B3: unit} still means the masking rule wherever it sits", [o.layer for o in obligations(dict(v2, test_layers={"B3": "unit"})) if o.kind == "B"][0] == "unit")
v3 = dict(v2, business_rules=["reconciliation masks the txn id", "NEW rule: audit every 409", "the limiter allows thirty per minute"])
v3, rep = assign_ids(v3, v2)
check("a removed item is retired and recorded; its number is never re-used",
      rep["retired"] == ["B1"] and v3["obligation_ids"]["retired"] == ["B1"] and v3["obligation_ids"]["business_rules"] == ["B3", "B4", "B2"], (rep, v3["obligation_ids"]))
v4 = dict(v3, business_rules=v3["business_rules"] + ["another new one"])
v4, rep = assign_ids(v4, v3)
check("…the next new rule is B5, not B1", rep["new"] == ["B5"] and v4["obligation_ids"]["retired"] == ["B1"])
legacy_pub = dict(C)                                   # published before the map existed
v5, rep = assign_ids(dict(C, business_rules=["the limiter allows thirty per minute", "the price is rate times months", "reconciliation masks the txn id"]), legacy_pub)
check("a legacy published contract (no map) migrates at its first revision: ids by text", v5["obligation_ids"]["business_rules"] == ["B2", "B1", "B3"] and rep["carried"] == 7)

print("\n== 3. the day's real history: the masking rule keeps one id from v2 to v8 ==")
FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "onode29", "contracts")
V = [json.load(open(p, encoding="utf-8")) for p in sorted(glob.glob(os.path.join(FX, "v*.json")))]
if len(V) == 8:
    assigned, pub = [], None
    for c in V:
        a, _ = assign_ids(c, pub)
        assigned.append(a)
        pub = a
    def id_of_text(c, needle):
        return next((o.id for o in obligations(c) if needle in o.text), None)
    ids = [id_of_text(c, "NEW (reconciliation masks txn_id)") for c in assigned]
    check("the masking rule carries ONE id across every version that has it (positions moved 7→7→9→7…)",
          len({i for i in ids if i}) == 1, ids)
    ids = [id_of_text(c, "NEW (rate limit the idempotent") for c in assigned if id_of_text(c, "NEW (rate limit the idempotent")]
    check("…the rate-limit rule, REWRITTEN at v3 (0.41 similarity — new env names, new structure), is re-identified "
          "exactly once and stable after: a miss costs a new id the next gates name, a false carry would be silent",
          len(ids) >= 6 and len(set(ids)) == 2 and ids[0] == ids[1] and len(set(ids[2:])) == 1, ids)
    check("v8 ends with a retired list and no duplicate ids",
          "retired" in assigned[-1]["obligation_ids"] and len({o.id for o in obligations(assigned[-1])}) == len(obligations(assigned[-1])), assigned[-1]["obligation_ids"])
else:
    check("fixtures present", False, len(V))

print("\n== 4. _apply_revision() ==")
import agents.prometheus.agent as pr  # noqa: E402
PUB = dict(v2, ticket="ONODE-29", test_layers={"B3": "unit"}, modifies={"cases": []}, summary="s")
m, errs = pr._apply_revision(PUB, {"ticket": "ONODE-29", "set": {"test_layers": {"B4": "unit"}, "modifies": {"cases": ["TC-007"]}}})
check("set: test_layers merged entry by entry, modifies replaced", errs == [] and m["test_layers"] == {"B3": "unit", "B4": "unit"} and m["modifies"] == {"cases": ["TC-007"]}, (m.get("test_layers"), errs))
m, errs = pr._apply_revision(PUB, {"append": {"business_rules": ["appended rule about runbooks"]}, "replace": {"B4": "NEW rule: audit every 409 (reworded)"}, "retire": ["B2"]})
check("append at the end, replace by id in place, retire removes the item",
      errs == [] and m["business_rules"] == ["reconciliation masks the txn id", "NEW rule: audit every 409 (reworded)", "the price is rate times months (an integer, THB)", "appended rule about runbooks"], (m.get("business_rules"), errs))
m2, rep = assign_ids(m, PUB)
check("…and assign_ids over the result: B4 kept (reworded), B2 retired, the appended rule is B5",
      m2["obligation_ids"]["business_rules"] == ["B3", "B4", "B1", "B5"] and rep["retired"] == ["B2"], (m2["obligation_ids"], rep))
_, errs = pr._apply_revision(PUB, {"set": {"business_rules": ["whole"]}, "retire": ["B9"], "append": {"summary": ["x"]}})
check("refusals: a list set whole, an unknown id, append to a non-list — all at once",
      len(errs) == 3 and any("never whole" in e for e in errs) and any("B9" in e for e in errs) and any("'summary'" in e for e in errs), errs)
m, errs = pr._apply_revision(dict(PUB, notes=["first"]), {"append": {"notes": ["second"], "out_of_scope": ["new key"]}})
check("append to any list key keeps what is there (ONODE-32 r3: set replaced notes whole ten times)",
      errs == [] and m["notes"] == ["first", "second"] and m["out_of_scope"] == ["new key"], (m.get("notes"), errs))
PUBM = dict(PUB, modifies={"cases": ["TC-002"], "cards": {"ONODE-8": ["TC-014"], "ONODE-16": ["TC-016"]}})
m, errs = pr._apply_revision(PUBM, {"set": {"modifies": {"cards": {"ONODE-10": ["TC-006"], "ONODE-12": ["TC-021"], "ONODE-16": []}, "cases": ["TC-004"]}}})
check("set.modifies.cards merges card by card: declared cards stay, [] removes one, cases replaced (ONODE-32 r6)",
      errs == [] and m["modifies"] == {"cases": ["TC-004"], "cards": {"ONODE-8": ["TC-014"], "ONODE-10": ["TC-006"], "ONODE-12": ["TC-021"]}}, (m.get("modifies"), errs))
m, errs = pr._apply_revision(dict(PUB, modifies={"cases": []}), {"set": {"modifies": {"cards": {"ONODE-8": ["TC-014"]}}}})
check("…a first cross-card declaration on a contract with none", errs == [] and m["modifies"] == {"cases": [], "cards": {"ONODE-8": ["TC-014"]}}, m.get("modifies"))
PUBW = dict(PUB, worked_examples=[{"input": {"vehicle": "car"}, "expected": {"price": 500}}])
m, errs = pr._apply_revision(PUBW, {"replace": {"W1": '{"input": {"vehicle": "car"}, "expected": {"price": 1500}}'},
                                    "append": {"worked_examples": ['{"input": {"vehicle": "motorcycle"}, "expected": {"price": 600}}']}})
check("a worked example sent as a JSON-encoded string is the object (ONODE-23, 9 Nov 2026)",
      errs == [] and m["worked_examples"] == [{"input": {"vehicle": "car"}, "expected": {"price": 1500}},
                                             {"input": {"vehicle": "motorcycle"}, "expected": {"price": 600}}], m.get("worked_examples"))
m, errs = pr._apply_revision(PUBW, {"replace": {"W1": "not json {"}})
check("…a string that does not decode stays as sent (the structure gate names it)", m["worked_examples"][0] == "not json {")
m, errs = pr._apply_revision(PUB, {"replace": {"B4": '{"looks": "like json"}'}})
check("…a rule that is a string stays a string", m["business_rules"][list(m["obligation_ids"]["business_rules"]).index("B4") if m.get("obligation_ids") else 1] in ('{"looks": "like json"}',) or '{"looks": "like json"}' in m["business_rules"], m.get("business_rules"))
_, errs = pr._apply_revision(PUB, {"bogus": 1})
check("an unknown change key is refused by name", len(errs) == 1 and "bogus" in errs[0], errs)
_, errs = pr._apply_revision(None, {"set": {}})
check("no published contract → a first version uses save_design_contract", errs and "first version" in errs[0])

print("\n== 5. revise_design_contract → save_design_contract ==")
import core.tools.apollo_client as apc  # noqa: E402
import core.agent_context as ac  # noqa: E402
_o = (apc.get_design_contract, pr.save_design_contract, ac._issue_key)
saved = []
apc.get_design_contract = lambda k: PUB if k == "ONODE-29" else None
pr.save_design_contract = lambda filename, content: saved.append((filename, content)) or "✅ Design Contract saved: x"
try:
    ac.set_issue_key("ONODE-29")
    out = pr.revise_design_contract('{"set": {"test_layers": {"B4": "unit"}}}')
    check("a patch (JSON text, no ticket) resolves the card from the thread, merges and saves",
          out.startswith("🩹 patch applied") and saved and saved[0][0] == "ONODE-29.json" and saved[0][1]["test_layers"] == {"B3": "unit", "B4": "unit"}, (out, saved))
    out = pr.revise_design_contract({"ticket": "ONODE-29", "retire": ["B9"]})
    check("a bad patch is refused before any save", out.startswith("❌ revise_design_contract refused") and len(saved) == 1, out)
finally:
    apc.get_design_contract, pr.save_design_contract = _o[0], _o[1]
    ac.set_issue_key(_o[2])

print("\n== 5b. a revision that saved is a save: revise → publish → task_complete is accepted (ONODE-32 r6) ==")
from core.config import settings as _st  # noqa: E402
_st.CURRENT_AGENT_NAME = "Prometheus"
_ol = (pr.query_qwen_with_retry, pr.execute_tool_dynamic, pr._themis_verdict)
script = ['{"action": "revise_design_contract", "args": {"changes": {"ticket": "LG-9", "set": {"modifies": {"cards": {"LG-1": ["TC-1"]}}}}}}',
          '{"action": "publish_design_contract", "args": {"issue_key": "LG-9"}}',
          '{"action": "task_complete", "args": {"summary": "revised and published"}}']
seen_tools = []
pr.query_qwen_with_retry = lambda history, **kw: script[min(len(seen_tools), len(script) - 1)]


def _fake_exec(action, args):
    seen_tools.append(action)
    if action == "revise_design_contract":
        return {"success": True, "output": "🩹 patch applied to the published LG-9 ({'set': 1}) → ✅ Design Contract saved: x"}
    return {"success": True, "output": "✅ Design Contract published to Apollo KB as 'LG-9-DESIGN'"}


pr.execute_tool_dynamic = _fake_exec
pr._themis_verdict = lambda key: {"approved": True}
try:
    r = pr.run_prometheus_task("Revise LG-9", job_id="lg_rev_saved", max_steps=6)
    check("the round ends on the first task_complete, nothing re-done",
          r == "revised and published" and seen_tools == ["revise_design_contract", "publish_design_contract"], (r, seen_tools))
finally:
    pr.query_qwen_with_retry, pr.execute_tool_dynamic, pr._themis_verdict = _ol

print("\n== 6. consumers ==")
import agents.athena.agent as at  # noqa: E402
CE = {"error_contract": [{"status": 400, "condition": "months bad", "body": {"detail": "m"}},
                         {"status": 503, "condition": "when DISABLE_X env is set", "body": {"detail": "off"}}],
      "business_rules": ["r"], "obligation_ids": {"error_contract": ["E7", "E2"]}, "test_layers": {"E2": "unit"}}
check("Athena: the unit-only error is the one whose ID is unit (E2 = the second item), not position 2 by name",
      [e["status"] for e in at._acceptance_errors(CE, CE["error_contract"])] == [400])
import agents.ares.agent as ares  # noqa: E402
if hasattr(ares, "_contract_brief"):
    b = ares._contract_brief(CE) if callable(getattr(ares, "_contract_brief", None)) else ""
    check("Ares's brief names the mapped ids", ("E7." in b and "E2." in b) or b == "", b[:200])
from core.artifact_diff import delta_errors  # noqa: E402
check("delta_errors: only what the current file adds; everything when there is no baseline",
      delta_errors(lambda rows: [f"bad {r}" for r in rows if r.startswith("b")], ["b1", "ok"], ["b1", "b2", "ok"]) == ["bad b2"]
      and delta_errors(lambda rows: [f"bad {r}" for r in rows], None, ["x"]) == ["bad x"])
_g = apc.get_design_contract
apc.get_design_contract = lambda k: PUB if k == "ONODE-29" else None
try:
    m, _ = pr._apply_revision(PUB, {"retire": ["B2"]})
    m, _ = assign_ids(m, PUB)
    check("the ids-stable gate: a retired id is recorded, not 'missing'", pr._check_ids_stable(dict(m, ticket="ONODE-29")) == [], pr._check_ids_stable(dict(m, ticket="ONODE-29")))
finally:
    apc.get_design_contract = _g

print("\n== 6b. a revision that changes an obligation's text must declare the delivered rows citing it ==")
import core.artifact_diff as _ad6  # noqa: E402
_dr6, _g6 = _ad6.delivered_rows, apc.get_design_contract
PUB6 = {"ticket": "ONODE-29", "business_rules": ["reconciliation masks the txn id, keeping the last 4 characters", "the price is rate times months"],
        "error_contract": [], "worked_examples": [], "edge_cases": []}
PUB6, _ = assign_ids(PUB6, None)
_ad6.delivered_rows = lambda ws, rel: ([{"CaseID": "TC-024", "Covers": "B1"}, {"CaseID": "TC-026", "Covers": "B1, W1"},
                                        {"CaseID": "TC-030", "Covers": "B2"}], True)
apc.get_design_contract = lambda k: PUB6 if k == "ONODE-29" else None
try:
    rev = dict(PUB6, business_rules=["reconciliation masks the txn id as '****' plus the last 2 characters", "the price is rate times months"])
    rev, _ = assign_ids(rev, PUB6)
    errs = pr._check_changed_vs_delivered(rev)
    check("B1 reworded (same id) → the rows citing it are named, the one citing B2 is not",
          len(errs) == 1 and "TC-024 (B1)" in errs[0] and "TC-026 (B1)" in errs[0] and "TC-030" not in errs[0], errs)
    check("…declared in modifies.cases, the revision passes",
          pr._check_changed_vs_delivered(dict(rev, modifies={"cases": ["TC-024", "TC-026"]})) == [])
    check("whitespace-only changes are not a change", pr._check_changed_vs_delivered(dict(rev, business_rules=[PUB6["business_rules"][0] + "  ", PUB6["business_rules"][1]], obligation_ids=PUB6["obligation_ids"])) == [])
finally:
    _ad6.delivered_rows, apc.get_design_contract = _dr6, _g6

print("\n== 6c. a business rule is a behaviour, not a statement (ONODE-32) ==")
c6 = {"business_rules": ["NEW (mask the by-id txn_id): GET /passes/{id} returns '****' + the last 2 characters",
                         "UNCHANGED (reconciliation): keeps its ONODE-29 behaviour",
                         "AMENDMENT (this card's round): the hardening tests must be amended",
                         "NEW (runbook): extend docs/runbook-txn-id-enumeration.md",
                         "the rate limit allows 60 reads per minute"]}
errs = pr._check_rules_are_behaviours(c6)
check("UNCHANGED → out_of_scope, AMENDMENT → notes, NEW (runbook) → files_to_touch; behaviours pass",
      len(errs) == 3 and "business_rules[1]" in errs[0] and "out_of_scope" in errs[0]
      and "business_rules[2]" in errs[1] and "notes" in errs[1] and "business_rules[3]" in errs[2] and "files_to_touch" in errs[2], errs)
check("…and a clean list passes", pr._check_rules_are_behaviours({"business_rules": [c6["business_rules"][0], c6["business_rules"][4]]}) == [])

print("\n== 7. the registries ==")
from core.roles import load_role  # noqa: E402
from core.guardrails import REGISTRY  # noqa: E402
check("revise_design_contract is on Prometheus's role and in TOOLS", "revise_design_contract" in load_role("Prometheus").tools and "revise_design_contract" in pr.TOOLS)
from tools.aidlc_map import incidents  # noqa: E402
inc = incidents()
check("the incident file parses and names real guardrails and a real replay",
      inc and all(g in REGISTRY for i in inc for g in i["guardrails"]) and all(os.path.isfile(os.path.join(ROOT, i["replay"])) for i in inc if i["replay"]),
      [(i["file"], [g for g in i["guardrails"] if g not in REGISTRY]) for i in inc])

print("\n== 9. a new Prometheus run chooses its branch again; a resumed one keeps it (ONODE-31) ==")


class _Stop(Exception):
    pass


_o9 = pr.agent_log_path
try:
    def _stop(*a, **k):
        raise _Stop()
    pr.agent_log_path = _stop
    pr._DESIGN_WORKSPACE_KEY = "ONODE-31"
    try:
        pr.run_prometheus_task("Design ONODE-31", job_id="x")
    except _Stop:
        pass
    check("a fresh run forgets the last run's checkout (its branch may have merged since)",
          pr._DESIGN_WORKSPACE_KEY is None, pr._DESIGN_WORKSPACE_KEY)
    pr._DESIGN_WORKSPACE_KEY = "ONODE-31"
    try:
        pr.run_prometheus_task("Design ONODE-31", job_id="x", resume=True)
    except _Stop:
        pass
    check("…a resumed run keeps it (its saved file may not be published yet)", pr._DESIGN_WORKSPACE_KEY == "ONODE-31")
finally:
    pr.agent_log_path = _o9
    pr._DESIGN_WORKSPACE_KEY = None

print("\n== 10. a rule REPLACED in place keeps its layer (ONODE-69, 16 Nov 2026) ==")
# three code-structure rules (unit) were re-worded; new text = new ids B11-B13, and test_layers still
# named the old ids. The new ones fell back to ACCEPTANCE and QA rows were written for rules about
# the repo's files.
from core.test_obligations import carry_layers  # noqa: E402

PUB_L = {"ticket": "ZZL-1", "business_rules": ["the API behaves as before", "the migrations folder does not exist in the repo",
                                               "no file references the old folder", "startup sends no DDL"],
         "edge_cases": ["grep of the repo for the old path returns nothing"],
         "test_layers": {"B2": "unit", "B3": "unit", "B4": "unit", "X1": "unit"}}
PUB_L, _ = assign_ids(PUB_L, None)
REV_L = dict(PUB_L, business_rules=["the API behaves as before",
                                    "every delivered test not named in modifies.unit_tests passes unedited and db/changelog is the only schema source",
                                    "no file references the old folder", "startup sends no DDL",
                                    "a brand new rule appended by this revision"])
REV_L, rep_l = assign_ids(REV_L, PUB_L)
check("the re-worded rule got a new id and the old one is retired (ids travel with their text)",
      rep_l["retired"] == ["B2"] and len(rep_l["new"]) == 2, rep_l)
before = {o.id: o.layer for o in obligations(REV_L)}
REV_L2, notes_l = carry_layers(REV_L, PUB_L)
after = {o.id: o.layer for o in obligations(REV_L2)}
new_id = [o.id for o in obligations(REV_L2) if o.kind == "B"][1]
check("without the carry it falls back to the kind's default (acceptance) - the ONODE-69 state",
      before[new_id] == "acceptance", before)
check("the replacement inherits the layer of the item it replaces, and the save says so",
      after[new_id] == "unit" and notes_l == [f"{new_id} replaces B2 and keeps its layer: unit"], (after, notes_l))
appended = [o.id for o in obligations(REV_L2) if o.kind == "B"][-1]
check("a rule that is simply NEW (appended) gets no inherited layer",
      after[appended] == "acceptance" and len(notes_l) == 1, after)
REV_L3 = dict(REV_L, test_layers=dict(REV_L["test_layers"], **{new_id: "both"}))
REV_L3b, notes_3 = carry_layers(REV_L3, PUB_L)
check("a layer the revision sets itself wins",
      {o.id: o.layer for o in obligations(REV_L3b)}[new_id] == "both" and notes_3 == [])
check("a first version (nothing published) is untouched", carry_layers(PUB_L, None) == (PUB_L, []))
check("the designer's save runs it right after the ids are assigned, and reports it",
      "carry_layers(contract, _pub" in open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read()
      and "layers kept: " in open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read())

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
