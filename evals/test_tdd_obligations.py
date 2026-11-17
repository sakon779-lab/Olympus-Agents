# -*- coding: utf-8 -*-
"""TDD red-first and the contract's test obligations, as code (2 Nov 2026).

  1. core/test_obligations: every W/E/X/B item of a contract gets an id and a layer
  2. ids are read back from test names: `[W4]`, `[W4, E1]`, `[e2][X6]` — a bare W4 is not a citation
  3. completion.tdd_red_first: a source CODE write is refused until a test run FAILED in this
     round (after a test write, or on a branch that already carries test changes); advisory/off
  4. completion.unit_obligations: the DoD refuses while a unit-layer id is not cited by a test
  5. the agent is handed its ids up front, in the first user message

No LLM, no network. Run: python evals/test_tdd_obligations.py
"""
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.test_obligations as to  # noqa: E402

CONTRACT = {
    "ticket": "ONODE-2",
    "worked_examples": [
        {"input": {"vehicle": "car", "months": 1}, "expected": {"price": 1500}},
        {"input": {"vehicle": "car", "months": 6}, "expected": {"price": 8100}},
    ],
    "error_contract": [
        {"condition": "vehicle missing", "status": 400, "body": {"detail": "vehicle is required"}},
        {"condition": "vehicle unknown", "status": 400, "body": {"detail": "vehicle must be car or motorcycle"}},
    ],
    "edge_cases": ["months exactly 5 and 6", "vehicle invalid AND months invalid -> vehicle error first"],
    "business_rules": ["Monthly rate: car = 1500 THB", "Discount tiers 0/10/20%"],
}

print("== 1. ids and layers come from the contract ==")
obs = {o.id: o for o in to.obligations(CONTRACT)}
check("W1 W2 E1 E2 X1 X2 B1 B2", sorted(obs) == ["B1", "B2", "E1", "E2", "W1", "W2", "X1", "X2"], sorted(obs))
check("worked examples and edge cases are the unit layer",
      all(obs[i].layer == "unit" for i in ("W1", "W2", "X1", "X2")))
check("errors are BOTH: unit exhaustively, acceptance once", obs["E1"].layer == "both")
check("business rules are acceptance", obs["B1"].layer == "acceptance" and not obs["B1"].unit)
check("an error reads condition → status detail", 'vehicle missing → 400 "vehicle is required"' in obs["E1"].text,
      obs["E1"].text)
moved = {o.id: o.layer for o in to.obligations(dict(CONTRACT, test_layers={"W2": "both", "X1": "nonsense"}))}
check("the contract can move one id (test_layers)", moved["W2"] == "both")
check("...and an unknown layer falls back to the default", moved["X1"] == "unit")
check("no contract → no obligations", to.obligations(None) == [] and to.obligations({}) == [])

print("\n== 2. citations are read back from test names ==")
src = '''
it("[W1] car 1 month → 1500", ...)
it("[W2, E1] two at once", ...)
test("[e2][X1] lower case and chained", ...)
it("W9 bare is not a citation", ...)
'''
check("bracket forms are cited", to.cited_ids(src) == {"W1", "W2", "E1", "E2", "X1"}, to.cited_ids(src))
cov = to.unit_coverage(CONTRACT, [src])
check("unit coverage requires W, E and X — not B", cov["required"] == ["W1", "W2", "E1", "E2", "X1", "X2"],
      cov["required"])
check("...and names what is missing", [o.id for o in cov["missing"]] == ["X2"], cov["missing"])
b = to.brief(CONTRACT, "unit")
check("the unit brief lists the ids and how to cite them",
      "[W1]" in b and "[X2]" in b and "[B1]" not in b and "in its NAME" in b, b[:300])
check("the acceptance brief lists E and B, not W", "[E1]" in to.brief(CONTRACT, "acceptance")
      and "[B2]" in to.brief(CONTRACT, "acceptance") and "[W1]" not in to.brief(CONTRACT, "acceptance"))

print("\n== 3. TDD: red first ==")
import core.guard_hooks as gh  # noqa: E402
import core.toolchain as tcm  # noqa: E402
from core.guard_runtime import Block, GuardCtx, Note  # noqa: E402

TC = {"tc": tcm.load("Hephaestus", "node-ts")}
orig_active = tcm.active
orig_branch = gh._branch_has_test_changes
tcm.active = lambda workspace=None, agent=None: TC["tc"]
BRANCH = {"tests": False}
gh._branch_has_test_changes = lambda tc: BRANCH["tests"]
state = {}


def before(action, args):
    return gh.tdd_red_first_before(GuardCtx("Hephaestus", action, args, "node-ts", state, {}))


def after(action, args, output, success=True):
    return gh.tdd_red_first_after(GuardCtx("Hephaestus", action, args, "node-ts", state, {},
                                           {"success": success, "output": output}))


RED = "❌ Command Failed (Exit Code 1):\n FAIL tests/passes.test.ts\n Test Files  1 failed (1)"
GREEN = "✅ Command Success:\n Test Files  1 passed (1)\n      Tests  3 passed (3)"
try:
    v = before("write_file", {"file_path": "src/passes.ts"})
    check("source before any test → BLOCKED", isinstance(v, Block) and "RED FIRST" in v.message, v)
    check("...and the message names the stack's test command", isinstance(v, Block) and "npx vitest run" in v.message)
    check("a test file may be written first", before("write_file", {"file_path": "tests/passes.test.ts"}) is None)
    check("config is not source (package.json)", before("write_file", {"file_path": "package.json"}) is None)
    after("write_file", {"file_path": "tests/passes.test.ts"}, "✅ File Written")
    after("run_command", {"command": "npx vitest run"}, GREEN)
    check("a GREEN run is not red — source still blocked",
          isinstance(before("edit_file", {"file_path": "src/passes.ts"}), Block))
    after("run_command", {"command": "npx vitest run"}, RED)
    check("after a FAILED run, source writes are open", before("write_file", {"file_path": "src/passes.ts"}) is None
          and state.get("red") is True, state)

    state.clear()
    after("run_command", {"command": "npx vitest run"}, RED)
    check("a failing run with NO test written and a clean branch is not red (pre-existing failure)",
          not state.get("red"), state)
    BRANCH["tests"] = True
    after("run_command", {"command": "npx vitest run"}, RED)
    check("a resumed branch that carries test changes: its failing run IS red", state.get("red") is True, state)
    BRANCH["tests"] = False

    state.clear()
    TC["tc"] = tcm.load("Hephaestus", "python-fastapi")
    check("python: src/x.py before a red run → BLOCKED", isinstance(before("write_file", {"file_path": "src/x.py"}), Block))
    check("python: tests/test_x.py is a test", before("write_file", {"file_path": "tests/test_x.py"}) is None)
    after("write_file", {"file_path": "tests/test_x.py"}, "ok")
    after("run_command", {"command": "python -m pytest tests/test_x.py"},
          "❌ Command Failed (Exit Code 2):\nERROR collecting tests/test_x.py\nImportError\n1 error in 0.1s")
    check("python: an import error of the module-to-be counts as red", state.get("red") is True, state)
    TC["tc"] = tcm.load("Hephaestus", "node-ts")

    state.clear()
    os.environ["OLYMPUS_TDD"] = "advisory"
    v = before("write_file", {"file_path": "src/passes.ts"})
    n = after("write_file", {"file_path": "src/passes.ts"}, "✅ File Written")
    check("advisory: not blocked", v is None)
    check("...but the agent is told once", isinstance(n, Note) and "advisory" in n.text, n)
    state.clear()
    os.environ["OLYMPUS_TDD"] = "off"
    check("off: not judged", before("write_file", {"file_path": "src/passes.ts"}) is None)
finally:
    os.environ.pop("OLYMPUS_TDD", None)
    tcm.active = orig_active
    gh._branch_has_test_changes = orig_branch

print("\n== 4. the DoD refuses uncited obligations ==")
import agents.hephaestus.agent as ha  # noqa: E402

orig_cc = ha._card_contract
ha._card_contract = lambda ws, key: CONTRACT
import core.contract_store as _cs0
_orig_dc0 = _cs0.delivered_contracts
_cs0.delivered_contracts = lambda scope, base_branch="main": []   # hermetic: no clone, nothing delivered
nodetc = tcm.load("Hephaestus", "node-ts")
with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "tests"))
    with open(os.path.join(ws, "tests", "passes.test.ts"), "w", encoding="utf-8") as f:
        f.write(src)
    # pinned: never ask a real clone what the project declares
    os.environ["OLYMPUS_OBLIGATIONS"] = "enforce"
    try:
        msg = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["src/passes.ts", "tests/passes.test.ts"])
        check("X2 uncited → REJECTED", msg.startswith("❌ REJECTED: contract obligations") and "[X2]" in msg, msg)
        check("...naming 1 of 6", "(1 of 6)" in msg, msg)
        check("...and only test files are read (src is not a citation)",
              ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["src/passes.ts"]).count("[") >= 6)
        with open(os.path.join(ws, "tests", "passes.test.ts"), "a", encoding="utf-8") as f:
            f.write('\nit("[X2] vehicle error wins when both are invalid", ...)\n')
        check("every id cited → accepted",
              ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"]) == "")
        os.remove(os.path.join(ws, "tests", "passes.test.ts"))
        os.environ["OLYMPUS_OBLIGATIONS"] = "advisory"
        check("advisory: reported, not refused",
              ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"]) == "")
        # 6 Nov 2026 (ONODE-23): an obligation a DELIVERED contract declares word for word, cited
        # by a test on the branch under THAT card's id (in a file this branch never changed), is
        # proven — not re-demanded
        os.environ["OLYMPUS_OBLIGATIONS"] = "enforce"
        ha._card_contract = lambda ws, key: CONTRACT
        import core.contract_store as _cs
        orig_dc = _cs.delivered_contracts
        DELIVERED = {"ticket": "ONODE-8", "edge_cases": ["something else", "vehicle invalid AND months invalid -> vehicle error first"]}
        _cs.delivered_contracts = lambda scope, base_branch="main": [("ONODE-8", DELIVERED, "2026-11-03")]
        try:
            with open(os.path.join(ws, "tests", "passes.test.ts"), "w", encoding="utf-8") as f:
                f.write(src)                                    # cites W1 W2 E1 E2 X1 — not X2
            with open(os.path.join(ws, "tests", "old.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("[X2] vehicle error wins (ONODE-8)", ...)\n')   # ONODE-8's X2 = the same text
            check("inherited: identical text in a delivered contract + cited under its id on the branch → accepted",
                  ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"]) == "",
                  ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"]))
            with open(os.path.join(ws, "tests", "old.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("[X1] something else (ONODE-8)", ...)\n')       # cites the OTHER id
            msg = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("...but a delivered id cited for a DIFFERENT text proves nothing", "[X2]" in msg, msg)
            # ONODE-46 (9 Nov 2026): the card re-declared a delivered error ANNOTATED
            # ("… (POST /passes) — UNCHANGED from ONODE-23 → 400 "vehicle is required"") — same error
            ANN = dict(CONTRACT, endpoints=[{"method": "POST", "path": "/passes"}], error_contract=[
                {"condition": "vehicle missing (POST /passes) — UNCHANGED from ONODE-23", "status": 400,
                 "body": {"detail": "vehicle is required"}}], edge_cases=[], worked_examples=[], business_rules=[])
            DLV = {"ticket": "ONODE-23", "endpoints": [{"method": "POST", "path": "/passes"}], "error_contract": [
                {"condition": "vehicle key absent or empty", "status": 400, "body": {"detail": "vehicle is required"}}]}
            ha._card_contract = lambda ws, key: ANN
            _cs.delivered_contracts = lambda scope, base_branch="main": [("ONODE-23", DLV, "2026-11-06")]
            with open(os.path.join(ws, "tests", "old.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("[E1] missing vehicle -> 400 (ONODE-23)", ...)\n')
            with open(os.path.join(ws, "tests", "passes.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("nothing cited here", ...)\n')
            check("inherited: the same error (status + detail) on the same endpoint, annotated differently → accepted",
                  ha._unit_obligation_gaps(ws, "ONODE-46", nodetc, ["tests/passes.test.ts"]) == "",
                  ha._unit_obligation_gaps(ws, "ONODE-46", nodetc, ["tests/passes.test.ts"]))
            _cs.delivered_contracts = lambda scope, base_branch="main": [
                ("ONODE-23", dict(DLV, endpoints=[{"method": "POST", "path": "/other"}]), "2026-11-06")]
            check("...but the same error on ANOTHER endpoint proves nothing",
                  "[E1]" in ha._unit_obligation_gaps(ws, "ONODE-46", nodetc, ["tests/passes.test.ts"]))
            _cs.delivered_contracts = lambda scope, base_branch="main": [("ONODE-23", dict(DLV, error_contract=[
                {"condition": "x", "status": 400, "body": {"detail": "plate is required"}}]), "2026-11-06")]
            check("...nor a different detail on the same endpoint",
                  "[E1]" in ha._unit_obligation_gaps(ws, "ONODE-46", nodetc, ["tests/passes.test.ts"]))
            # ONODE-68 (17 Nov 2026): a card's SECOND round after its first merged. The revision
            # appended obligations; the developer wrote the new code and new tests, and the DoD
            # refused him three times for the 18 ids round one had delivered — their tests are on
            # main, not in this branch's diff, and inheritance only looked at OTHER cards.
            REV = dict(CONTRACT, edge_cases=list(CONTRACT["edge_cases"]) + ["a malformed Content-Length answers 400 Bad Request"])
            from core.test_obligations import obligations as ha_obligations
            new_id = [o.id for o in ha_obligations(REV) if o.kind == "X"][-1]
            ha._card_contract = lambda ws, key: REV
            _cs.delivered_contracts = lambda scope, base_branch="main": [("ONODE-2", CONTRACT, "2026-11-17")]
            with open(os.path.join(ws, "tests", "onode-2-passes.test.ts"), "w", encoding="utf-8") as f:
                f.write(src + '\nit("[X2] vehicle error wins when both are invalid", ...)\n')   # round one, on main
            with open(os.path.join(ws, "tests", "passes.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("[%s] malformed Content-Length -> 400", ...)\n' % new_id)           # this round's diff
            got = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("a later round of the SAME card: ids it already delivered (same text on main, cited by its own "
                  "unchanged tests) are not demanded again", got == "", got)
            with open(os.path.join(ws, "tests", "passes.test.ts"), "w", encoding="utf-8") as f:
                f.write('it("nothing new cited", ...)\n')
            got = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("…the NEW obligation of this round is still demanded", f"[{new_id}]" in got and "(1 of 7)" in got, got)
            REWORDED = dict(REV, edge_cases=["vehicle invalid AND months invalid -> MONTHS error first"] + REV["edge_cases"][1:])
            ha._card_contract = lambda ws, key: REWORDED
            got = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("…and so is a delivered id whose TEXT this revision changed (the old test proves the old rule)",
                  "[X1]" in got, got)
            ha._card_contract = lambda ws, key: REV
            os.rename(os.path.join(ws, "tests", "onode-2-passes.test.ts"), os.path.join(ws, "tests", "other-card.test.ts"))
            got = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("…a test file that does not name the card proves nothing for it ([W1] is every card's W1)",
                  "[W1]" in got, got)
            os.remove(os.path.join(ws, "tests", "other-card.test.ts"))
            ha._card_contract = lambda ws, key: CONTRACT
            _cs.delivered_contracts = lambda scope, base_branch="main": (_ for _ in ()).throw(RuntimeError("no clone"))
            msg = ha._unit_obligation_gaps(ws, "ONODE-2", nodetc, ["tests/passes.test.ts"])
            check("...and when delivered contracts cannot be read, nothing is inherited (strict)", "[X2]" in msg, msg)
        finally:
            _cs.delivered_contracts = _cs0.delivered_contracts   # back to the hermetic stub
            os.remove(os.path.join(ws, "tests", "old.test.ts"))
            os.remove(os.path.join(ws, "tests", "passes.test.ts"))
        ha._card_contract = lambda ws, key: None
        check("no contract → nothing to hold the tests to", ha._unit_obligation_gaps(ws, "X-1", nodetc, []) == "")
    finally:
        os.environ.pop("OLYMPUS_OBLIGATIONS", None)
        ha._card_contract = orig_cc

hsrc = open(os.path.join(ROOT, "agents", "hephaestus", "agent.py"), encoding="utf-8").read()
turn = hsrc.split("def _turn", 1)[1]
check("the DoD calls it after the repo gates, before asking GitHub for the PR",
      turn.index("the repo's own gates fail") < turn.index("_unit_obligation_gaps(") < turn.index("_open_pr_count("))

print("\n== 5. the agent is handed its ids up front ==")
import core.contract_store as cs  # noqa: E402

orig_cfg = cs.contract_from_git
cs.contract_from_git = lambda key, base_branch="main": CONTRACT if key == "ONODE-2" else None
try:
    st = ha._initial_state("Implement ONODE-2 in the repo.", "tdd_eval", 10)
    first = st["history"][1]["content"]
    check("the first user message carries the unit obligations", "Test obligations" in first and "[X2]" in first,
          first[-400:])
    st = ha._initial_state("Implement ZZ-1 in the repo.", "tdd_eval2", 10)
    check("...and a card without a contract gets no empty section", "Test obligations" not in st["history"][1]["content"])
finally:
    cs.contract_from_git = orig_cfg

from core.roles import load_role  # noqa: E402

role = load_role("Hephaestus")
check("Hephaestus's role declares both guardrails",
      "completion.tdd_red_first" in role.guardrails and "completion.unit_obligations" in role.guardrails)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
