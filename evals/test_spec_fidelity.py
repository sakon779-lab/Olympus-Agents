# -*- coding: utf-8 -*-
"""A Playwright spec must do what its CSV row says — including the row's WORLD (3 Nov 2026).

Robot had DatabaseLibrary, `Arm Mock Expectation` and a CSV-fidelity check; Playwright had a
sentence in a skill. A stateful row could ship as one HTTP call and a status check — green, with
the database never read and the external service never stubbed. Now:

  1. _spec_cases reads `test("TC-001 …")` bodies
  2. the Robot checks carry over: every CaseID, no moved status, every detail / body field
  3. the row's world: SQL → `db`, Post-Assertions → `db.value`/`db.rows`, `Mock …` → `mock.arm(`
  4. the guard: a Note on write, publishing blocked until the spec agrees, nothing else touched
  5. the delivered ONODE-4 spec passes as it is (no false alarm on a real, faithful suite)

No LLM, no network. Run: python evals/test_spec_fidelity.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:600])


import agents.artemis.agent as aa  # noqa: E402

HEADER = "CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown,Covers\n"
CSV = HEADER + (
    "TC-001,Negative,Verify 400 when plate empty,Mock: None,\"Call POST /passes with JSON {'plate': ''}\","
    "\"HTTP 400 Bad Request. JSON contains {'detail': 'plate is required'}\",None,None,E1\n"
    "TC-002,Positive,Verify pass bought,\"Mock POST /charge to return HTTP 200 with JSON {'status': 'SUCCESS'}\","
    "\"Call POST /passes with JSON {'plate': 'P<dynamic_id>'}\","
    "\"HTTP 201 Created. JSON contains {'txn_id': 'mock_txn_1', 'status': 'ACTIVE'}\","
    "Execute SQL: SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 1,"
    "Execute SQL: DELETE FROM passes WHERE plate = 'P<dynamic_id>';,B1\n")

GOOD = '''import { test, expect } from "../../resources/playwright/fixtures";
test.describe("X-1", () => {
  test("TC-001 rejects an empty plate", async ({ api }) => {
    const res = await api.post("/passes", { data: { plate: "" } });
    expect(res.status()).toBe(400);
    expect(await res.json()).toEqual({ detail: "plate is required" });
  });
  test("TC-002 buys a pass", async ({ api, db, mock, dynamicId }) => {
    try {
      await mock.arm("POST", "/charge", 200, { status: "SUCCESS", txn_id: "mock_txn_1" });
      const res = await api.post("/passes", { data: { plate: `P${dynamicId}` } });
      expect(res.status()).toBe(201);
      expect(await res.json()).toMatchObject({ txn_id: "mock_txn_1", status: "ACTIVE" });
      expect(await db.value(`SELECT count(*) FROM passes WHERE plate = 'P${dynamicId}'`)).toBe(1);
    } finally {
      await db.exec(`DELETE FROM passes WHERE plate = 'P${dynamicId}'`);
    }
  });
});
'''
SHALLOW = '''import { test, expect } from "@playwright/test";
test("TC-001 rejects an empty plate", async ({ request }) => {
  const res = await request.post("/passes", { data: { plate: "" } });
  expect(res.status()).toBe(422);
});
test("TC-002 buys a pass", async ({ request }) => {
  const res = await request.post("/passes", { data: { plate: "P1" } });
  expect(res.status()).toBe(201);
  expect((await res.json()).status).toBe("ACTIVE");
});
'''

with tempfile.TemporaryDirectory() as ws:
    os.makedirs(os.path.join(ws, "test_designs"))
    os.makedirs(os.path.join(ws, "tests", "x"))
    with open(os.path.join(ws, "test_designs", "X-1.csv"), "w", encoding="utf-8") as f:
        f.write(CSV)
    spec = os.path.join(ws, "tests", "x", "X-1.spec.ts")

    def problems(text):
        with open(spec, "w", encoding="utf-8") as f:
            f.write(text)
        return aa._check_spec_fidelity(spec, ws)

    print("== 1. cases are read from the spec ==")
    cases = aa._spec_cases(GOOD)
    check("two cases, each its own body", sorted(cases) == ["TC-001", "TC-002"]
          and "mock.arm" in cases["TC-002"] and "mock.arm" not in cases["TC-001"], sorted(cases))

    print("== 1b. a test whose row was retired is named (ONODE-32 r8: TC-011 stayed on QA main) ==")
    extra = GOOD.rstrip().rstrip("});").rstrip() + '''
  test("TC-011 masking is unconditional", async ({ api }) => {
    expect((await api.get("/passes/1")).status()).toBe(200);
  });
});
'''
    got = problems(extra)
    check("the extra test is a fidelity problem", any(p.startswith("TC-011:") and "no row" in p for p in got), got)
    check("…and the round's own orphan list names it", aa._orphan_tests(ws, "X-1") == ["TC-011"], aa._orphan_tests(ws, "X-1"))
    problems(GOOD)
    check("…gone once the test is deleted", aa._orphan_tests(ws, "X-1") == [])

    print("== 1c. the row's VALUES, asserted unconditionally (ONODE-23 TC-014/TC-015, 8 Nov 2026) ==")
    good_cases = aa._spec_cases(GOOD)
    tc2 = good_cases.get("TC-002", "")
    want = aa._csv_expectations(os.path.join(ws, "test_designs", "X-1.csv")).get("TC-002", {})
    vals = sorted((want.get("body_values") or {}).items())
    check("the row's literal body values are read", any(k == "status" and "ACTIVE" in v for k, v in vals), vals)
    other = GOOD.replace('status: "ACTIVE"', 'status: "PENDING"')
    got = problems(other)
    check("a test asserting a different value than its row is named (dispute, never rewrite)",
          any(p.startswith("TC-002:") and "never asserts that value" in p for p in got), got)
    commented = other.replace('expect(await res.json())', '// the row says ACTIVE\n      expect(await res.json())')
    check("…a value only quoted in a comment does not count as asserted",
          any(p.startswith("TC-002:") and "never asserts that value" in p for p in problems(commented)))
    cond = GOOD.replace('expect(res.status()).toBe(201);', 'if (res.status() === 201) { expect(res.status()).toBe(201); }')
    check("an expectation under `if (...status()...)` is named",
          any("conditional" in p for p in problems(cond)), problems(cond))
    problems(GOOD)

    print("\n== 2+3. the faithful spec passes; the shallow one is named ==")
    check("a faithful spec has no problems", problems(GOOD) == [], problems(GOOD))
    # ONODE-24 (6 Nov 2026): `hidden` attribute asserted after toBeHidden() went red — green on a
    # button the user could see (CSS beat the attribute)
    p = problems(GOOD.replace("expect(res.status()).toBe(400)",
                              "expect(res.status()).toBe(400);\n    await expect(page.getByTestId('buy-button')).toHaveAttribute(\"hidden\", \"\")", 1))
    check("asserting the `hidden` attribute is refused, with the case and the fix",
          any("asserts the `hidden` ATTRIBUTE" in x and "toBeHidden()" in x and x.startswith("TC-001") for x in p), p)
    check("toBeHidden() itself is fine", problems(GOOD.replace("expect(res.status()).toBe(400)",
          "expect(res.status()).toBe(400);\n    await expect(page.getByTestId('buy-button')).toBeHidden()", 1)) == [])
    # 6 Nov 2026: a UI row — Screen shows / Screen hides
    with open(os.path.join(ws, "test_designs", "X-2.csv"), "w", encoding="utf-8") as f:
        f.write(HEADER + "TC-001,Negative,no vehicle,Mock: None,\"Open GET /web/quote; tap 'quote-button'\","
                "\"Screen shows ['vehicle is required']; Screen hides ['ซื้อเลย', '4500 THB']\",None,None,B1\n")
    spec2 = os.path.join(ws, "tests", "x", "X-2.spec.ts")

    def problems2(text):
        with open(spec2, "w", encoding="utf-8") as f:
            f.write(text)
        return aa._check_spec_fidelity(spec2, ws)
    UI_OK = ('import { test, expect } from "@playwright/test";\n'
             'test("TC-001 no vehicle", async ({ page }) => {\n  await page.goto("/web/quote");\n'
             '  await page.getByTestId("quote-button").click();\n'
             '  await expect(page.getByText("vehicle is required")).toBeVisible();\n'
             '  await expect(page.getByTestId("buy-button")).toBeHidden();\n'
             '  await expect(page.getByText("4500 THB")).not.toBeVisible();\n});\n')
    check("a UI row: shown text mentioned + one absence assertion per hidden text = faithful", problems2(UI_OK) == [], problems2(UI_OK))
    p = problems2(UI_OK.replace('  await expect(page.getByText("4500 THB")).not.toBeVisible();\n', ""))
    check("one hidden text without its absence assertion is named with the count",
          any("hides ['ซื้อเลย', '4500 THB']" in x and "1 visibility-absence" in x for x in p), p)
    p = problems2(UI_OK.replace('vehicle is required', 'something else'))
    check("a shown text the test never mentions is named", any("screen shows 'vehicle is required'" in x for x in p), p)
    p = "\n".join(problems(SHALLOW))
    check("a moved status is caught", "expects HTTP 400 but the test asserts 422" in p, p)
    check("a missing detail is caught", "'plate is required'" in p, p)
    check("an unread body field is caught", "'txn_id'" in p, p)
    check("SQL in the row without `db` is caught", "TC-002: the row seeds/cleans the database" in p, p)
    check("Post-Assertions never read back is caught", "TC-002: the row's Post-Assertions" in p, p)
    check("a Mock in the row without mock.arm( is caught", "TC-002: the row arms an external reply" in p, p)
    check("...and TC-001 (no world) is not held to db/mock", "TC-001: the row seeds" not in p, p)
    p = "\n".join(problems(GOOD.replace("await db.value(", "await db.exec(")))
    check("Post-Assertions through db.exec (no read) is not a read", "Post-Assertions" in p, p)
    shared = GOOD.replace('    try {\n      await mock.arm("POST", "/charge", 200, { status: "SUCCESS", txn_id: "mock_txn_1" });\n', "    try {\n")
    shared = shared.replace('test.describe("X-1", () => {\n', 'test.describe("X-1", () => {\n  test.beforeEach(async ({ mock }) => {\n    await mock.arm("POST", "/charge", 200, { status: "SUCCESS", txn_id: "mock_txn_1" });\n  });\n')
    check("a stub armed in beforeEach serves the case", problems(shared) == [], problems(shared))
    p = "\n".join(problems(GOOD.replace('test("TC-002', 'test("TC-099')))
    check("a CSV case with no test is caught", "TC-002: in the CSV but not in the spec" in p, p)

    print("\n== 4. the guard ==")
    import core.guard_hooks as gh  # noqa: E402
    from core.guard_runtime import Block, GuardCtx, Note  # noqa: E402

    # the hook resolves a relative path against the agent's workspace; point it at this one
    orig_sp = gh._spec_problems
    gh._spec_problems = lambda path: aa._check_spec_fidelity(os.path.join(ws, path), ws)
    state = {}
    try:
        problems(SHALLOW)
        n = gh.spec_fidelity_after(GuardCtx("Artemis", "write_file", {"file_path": "tests/x/X-1.spec.ts"},
                                            "playwright", state, {}, {"success": True}))
        check("writing an unfaithful spec gets a Note at once", isinstance(n, Note) and "db.exec" in n.text, n)
        b = gh.spec_fidelity_before(GuardCtx("Artemis", "git_commit", {"message": "x"}, "playwright", state, {}))
        check("...and git_commit is BLOCKED", isinstance(b, Block) and "does not do what the CSV says" in b.message, b)
        check("other actions pass", gh.spec_fidelity_before(GuardCtx("Artemis", "run_project_checks", {},
                                                                     "playwright", state, {})) is None)
        problems(GOOD)
        check("once the spec agrees, git_commit goes through",
              gh.spec_fidelity_before(GuardCtx("Artemis", "create_pr", {"title": "x"}, "playwright", state, {})) is None)
        check("a .robot write is none of its business",
              gh.spec_fidelity_after(GuardCtx("Artemis", "write_file", {"file_path": "tests/x/X-1.robot"},
                                              "robot-framework", {}, {}, {"success": True})) is None)
        # ONODE-12: a RESUMED branch carries a spec this round never wrote — it is still checked
        problems(SHALLOW)
        orig_bs = gh._branch_specs
        gh._branch_specs = lambda: ["tests/x/X-1.spec.ts"]
        try:
            b = gh.spec_fidelity_before(GuardCtx("Artemis", "git_push", {}, "playwright", {}, {}))
            check("a stale spec on the branch blocks git_push though nothing was written this round",
                  isinstance(b, Block), b)
        finally:
            gh._branch_specs = orig_bs
    finally:
        gh._spec_problems = orig_sp

    print("\n== 4b. at publish, an untouched test under an untouched row is not this round's (ONODE-40) ==")
    import core.tools.git_ops as _go4b  # noqa: E402
    from core.config import settings as _st4b  # noqa: E402
    _o4b = (_go4b.run_git_cmd, type(_st4b).AGENT_WORKSPACE)
    csv_now = open(os.path.join(ws, "test_designs", "X-1.csv"), encoding="utf-8").read()
    try:
        type(_st4b).AGENT_WORKSPACE = property(lambda self: ws)
        # main: TC-001 shallow (a legacy problem), TC-002 faithful; the branch changes TC-002 only
        legacy = SHALLOW.split('test("TC-002')[0] + 'test("TC-002' + GOOD.split('test("TC-002')[1]
        _go4b.run_git_cmd = lambda cmd, cwd=None, **kw: (legacy if cmd.endswith(".spec.ts") else csv_now) \
            if cmd.startswith("git show origin/main:") else ""
        problems(legacy.replace("buys a pass", "buys a pass (reworded)"))
        got = gh._spec_problems("tests/x/X-1.spec.ts")
        check("TC-001's old problem is not this round's when neither its test nor its row changed",
              not any(p.startswith("TC-001:") for p in got), got)
        _go4b.run_git_cmd = lambda cmd, cwd=None, **kw: (legacy if cmd.endswith(".spec.ts")
                                                        else csv_now.replace("TC-001,", "TC-001,X", 1)) \
            if cmd.startswith("git show origin/main:") else ""
        check("…but it is when the row changed this round (the test must follow its row)",
              any(p.startswith("TC-001:") for p in gh._spec_problems("tests/x/X-1.spec.ts")))
    finally:
        _go4b.run_git_cmd, type(_st4b).AGENT_WORKSPACE = _o4b

print("\n== 5. the delivered ONODE-4 suite passes as it is ==")
QA = r"D:\Project\qa-automation-repo"


def _show(rel):
    r = subprocess.run(["git", "-C", QA, "show", f"origin/main:{rel}"], capture_output=True, text=True,
                       encoding="utf-8")
    return r.stdout if r.returncode == 0 else None


csv_text, spec_text = _show("test_designs/ONODE-4.csv"), _show("tests/node_demo/ONODE-4.spec.ts")
if csv_text and spec_text:
    with tempfile.TemporaryDirectory() as ws:
        os.makedirs(os.path.join(ws, "test_designs"))
        os.makedirs(os.path.join(ws, "tests", "node_demo"))
        open(os.path.join(ws, "test_designs", "ONODE-4.csv"), "w", encoding="utf-8").write(csv_text)
        sp = os.path.join(ws, "tests", "node_demo", "ONODE-4.spec.ts")
        open(sp, "w", encoding="utf-8").write(spec_text)
        got = aa._check_spec_fidelity(sp, ws)
        check("ONODE-4.spec.ts (28 stateless rows) has no problems", got == [], got)
else:
    print("  SKIP no QA clone with ONODE-4 on origin/main")

print("\n== raw bytes under a JSON Content-Type are a Buffer (ONODE-46, 9 Nov 2026) ==")
from agents.artemis.agent import raw_string_json_bodies  # noqa: E402
SPEC = """
test("TC-001 malformed", async ({ api }) => {
  const res = await api.post("/passes", {
    headers: { "Content-Type": "application/json" },
    data: "{bad",
  });
});
test("TC-002 raw ok", async ({ api }) => {
  const res = await api.post("/passes", { headers: { "content-type": "application/json" }, data: Buffer.from("{bad") });
});
test("TC-003 object", async ({ api }) => {
  const res = await api.post("/passes", { headers: { "Content-Type": "application/json" }, data: { vehicle: "car" } });
});
test("TC-004 helper", async ({ api }) => {
  const res = await api.post("/passes", { headers: { "Content-Type": "application/json" }, data: padded(1048576) });
});
test("TC-005 xml", async ({ api }) => {
  const res = await api.post("/passes", { headers: { "Content-Type": "application/xml" }, data: "<a/>" });
});
"""
lines = raw_string_json_bodies(SPEC)
check("a string `data` under a JSON Content-Type is named (literal and string-returning call)",
      len(lines) == 2 and lines[0] == 3, lines)
check("…a Buffer, an object, or a non-JSON Content-Type is not", all(x not in lines for x in (10, 13, 19)), lines)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
