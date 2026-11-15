# -*- coding: utf-8 -*-
"""Do the round's tests catch a bug in the round's code? (core/mutation.py, OLY-47, 14 Nov 2026)

After Meta's ACH: a few faults in the lines the branch adds, the stack's test command must turn
red on each. Real git, a real test command, no LLM, no network.

Run: python evals/test_mutation.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import core.mutation as mu  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


print("== 1. one small fault per line, never inside a string or a comment ==")
for line, want in [
    ("    if n >= 10:", "    if n > 10:"),
    ("    return a === b;", "    return a !== b;"),
    ("    ok = x and y", "    ok = x or y"),
    ("    return total + fee", "    return total - fee"),
    ("    limit = 30", "    limit = 31"),
    ("  if (a && b) {", "  if (a || b) {"),
]:
    got = mu.mutate_line(line)
    check(f"{line.strip()!r} -> {want.strip()!r}", got and got[0] == want, got)
check("a string's content is never mutated", mu.mutate_line('    msg = "a >= b and 10"') is None,
      mu.mutate_line('    msg = "a >= b and 10"'))
check("a comment is never mutated", mu.mutate_line("    x = y  # if a >= 10") is None)
check("imports, defs and type lines are skipped",
      all(mu.mutate_line(s) is None for s in ("import os", "from a import b", "def f(x=1):",
                                               "export type T = 1 | 2", "interface X { a: 1 }")))

print("\n== 1b. a line inside a multi-line string or template is text, not code (ONODE-50) ==")
TS = ("export function page(n: number): string {\n"
      "  return `<!doctype html>\n"
      "<meta charset=\"utf-8\">\n"
      "  :root { --space-4: 24px; }\n"
      "  <p>${n > 10 ? 'many' : 'few'}</p>`;\n"
      "}\n")
lit = mu.literal_oracle("src/page.ts", TS)
ln = TS.split("\n")
check("HTML inside a template literal is not mutated",
      mu.mutate_line(ln[2], lambda c: lit(3, c)) is None, mu.mutate_line(ln[2], lambda c: lit(3, c)))
check("…nor CSS in it", mu.mutate_line(ln[3], lambda c: lit(4, c)) is None)
got = mu.mutate_line(ln[4], lambda c: lit(5, c))
check("…but a ${…} substitution is code again", got and "n >= 10" in got[0], got)
PY = 'def f(n):\n    doc = """\n    a >= b and 10\n    """\n    return n >= 10\n'
plit = mu.literal_oracle("src/f.py", PY)
pl = PY.split("\n")
check("a Python triple-quoted string's inner line is not mutated",
      mu.mutate_line(pl[2], lambda c: plit(3, c)) is None)
check("…the code after it is", (mu.mutate_line(pl[4], lambda c: plit(5, c)) or [""])[0].endswith("n > 10"))

print("\n== 2. against a real branch: weak tests let faults live, strong tests kill them ==")
tmp = tempfile.mkdtemp(prefix="olympus_mutation_")


def git(*a):
    subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                   check=True, capture_output=True)


def write(rel, text):
    p = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


SRC = ("def price(months, car):\n"
       "    if months >= 12:\n"
       "        return months * 450 if car else months * 90\n"
       "    return months * 500 if car else months * 100\n")
try:
    git("init", "-q", "-b", "main")
    write("README.md", "x\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "feature/ZZM-1")
    src = write("src/price.py", SRC)
    write("tests/check_weak.py", "import sys; sys.path.insert(0, 'src')\nfrom price import price\n"
                                 "assert isinstance(price(1, True), int)\n")
    write("tests/check_strong.py", "import sys; sys.path.insert(0, 'src')\nfrom price import price\n"
                                   "assert price(1, True) == 500 and price(1, False) == 100\n"
                                   "assert price(11, True) == 5500 and price(12, True) == 5400\n"
                                   "assert price(12, False) == 1080\n")
    git("add", "-A")
    git("commit", "-q", "-m", "ZZM-1: price")
    is_src = lambda p: p.startswith("src/")
    check("the lines the branch added are found", mu.added_lines(tmp).get("src/price.py") == [1, 2, 3, 4],
          mu.added_lines(tmp))
    weak = mu.run(tmp, "python tests/check_weak.py", is_src, limit=4)
    check("a weak test lets faults survive", weak["baseline_ok"] and weak["survived"] >= 2, [
        (m.line, m.label, m.status) for m in weak["mutants"]])
    rep = mu.report(weak)
    check("…and the report names each survivor with the line and the bug",
          "src/price.py:2 in price" in rep and "bug:" in rep and "differs between `was` and `bug`" in rep, rep)
    with open(src, encoding="utf-8", newline="") as f:
        check("the source file is restored byte for byte after every mutant", f.read() == SRC)
    strong = mu.run(tmp, "python tests/check_strong.py", is_src, limit=4)
    check("a test that asserts the values kills them all",
          strong["counted"] >= 3 and strong["survived"] == 0, [(m.line, m.label, m.status) for m in strong["mutants"]])
    check("…and has nothing to report", mu.report(strong) == "")

    red = mu.run(tmp, "python -c \"raise SystemExit(1)\"", is_src, limit=4)
    check("a red suite without any mutant judges nothing", red["baseline_ok"] is False and red["counted"] == 0)

    calls = []

    def fake(ws, cmd, t):
        calls.append(cmd)
        return 0, ""
    mu.run(tmp, "x", lambda p: False, limit=4, runner=fake)
    check("no source lines added = no test run at all", calls == [])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 3. a mutant that does not parse is stillborn, never a kill ==")
tmp = tempfile.mkdtemp(prefix="olympus_mutation_sb_")
try:
    git("init", "-q", "-b", "main")
    write("README.md", "x\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    write("src/a.py", "def f(a, b):\n    return a == b\n")
    git("add", "-A")
    git("commit", "-q", "-m", "ZZM-2: f")
    orig = mu.mutate_line
    mu.mutate_line = lambda line, is_literal=None: (line + " ((", "broken") if "return" in line else None
    try:
        r = mu.run(tmp, "python -c \"pass\"", lambda p: p.startswith("src/"), limit=2)
    finally:
        mu.mutate_line = orig
    check("a syntax-error mutant is stillborn and not counted",
          [m.status for m in r["mutants"]] == ["stillborn"] and r["counted"] == 0, [m.status for m in r["mutants"]])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 3b. the same survivors are re-judged after the fix, and code the branch CALLS is judged too ==")
PASSES = ("def discount(months):\n"
          "    if months <= 5:\n"
          "        return 0\n"
          "    if months <= 11:\n"
          "        return 10\n"
          "    return 20\n"
          "\n\n"
          "def quote(months):\n"
          "    return 1500 * months * (100 - discount(months)) // 100\n")
PYTEST = f'"{sys.executable}" -m pytest -q -p no:cacheprovider'
WEAK = "import sys; sys.path.insert(0, 'src')\nfrom buy import page\ndef test_page():\n    assert page(1).endswith('THB')\n"
STRONG_PASSES = ("import sys; sys.path.insert(0, 'src')\nfrom passes import quote\ndef test_tiers():\n"
                 "    assert [quote(m) for m in (5, 6, 11, 12)] == [7500, 8100, 14850, 14400]\n")
is_src = lambda p: p.startswith("src/")


def reuse_repo(main_tests: dict):
    """ONODE-56's shape: main has the shared rule; the branch's page drops its own copy and calls it."""
    global tmp
    tmp = tempfile.mkdtemp(prefix="olympus_mutation_reach_")
    git("init", "-q", "-b", "main")
    write("src/passes.py", PASSES)
    for rel, text in main_tests.items():
        write(rel, text)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "feature/ZZM-3")
    write("src/buy.py", "from passes import quote\n\n\ndef page(months):\n    price = quote(months)\n"
                        "    return f\"{price} THB\"\n")
    write("tests/test_buy.py", WEAK)
    git("add", "-A")
    git("commit", "-q", "-m", "ZZM-3: buy reuses quote")
    return tmp


try:
    reuse_repo({"tests/test_smoke.py": "def test_smoke():\n    assert True\n"})   # nothing pins passes.py
    reach = mu.reached_lines(tmp, mu.added_lines(tmp), is_src)
    check("the functions the added lines call are found, to depth 2 (quote → discount)",
          set(reach.get("src/passes.py", {})) >= {2, 4, 10}, reach)
    r1 = mu.run(tmp, PYTEST, is_src, limit=4, reached_limit=4)
    surv = [m for m in r1["mutants"] if m.status == "survived"]
    check("with no operator added, the code the branch now calls is what gets mutated",
          r1["mutants"] and all(m.scope == "reached" for m in r1["mutants"]),
          [(m.path, m.line, m.scope) for m in r1["mutants"]])
    check("…and when no test anywhere pins it, the faults survive", len(surv) >= 2,
          [(m.line, m.label, m.status) for m in r1["mutants"]])
    rep = mu.report(r1)
    check("…the report says it is code the branch calls, with the chain back to the branch's line",
          "now CALLS" in rep and "quote <- src/buy.py:5" in rep and "in discount" in rep, rep)
    # the developer sharpens the test, AT the boundaries the survivors name
    with open(os.path.join(tmp, "tests/test_buy.py"), "w", encoding="utf-8", newline="\n") as f:
        f.write("import sys; sys.path.insert(0, 'src')\nfrom buy import page\n"
                "def test_page():\n"
                "    assert [page(m) for m in (5, 6, 11, 12)] == ['7500 THB', '8100 THB', '14850 THB', '14400 THB']\n")
    git("commit", "-q", "-am", "ZZM-3: test the tier boundaries")
    saved = [m.as_dict() for m in surv]
    r2 = mu.run(tmp, PYTEST, is_src, recheck=[mu.Mutant.from_dict(d) for d in saved])
    check("re-run: the SAME faults, nothing new", [(m.path, m.line, m.label) for m in r2["mutants"]]
          == [(d["path"], d["line"], d["label"]) for d in saved], r2["mutants"])
    check("…and the new test kills every one of them", r2["survived"] == 0 and r2["counted"] == len(saved),
          [(m.line, m.status) for m in r2["mutants"]])
    left = mu.Mutant("a.py", 1, "x", "y", "l", "survived")
    check("…which the next report names as killed since the last check",
          "killed since the last check" in mu.report({"mutants": [left], "killed": 0, "counted": 1},
                                                     killed_since=r2["mutants"]))
    with open(os.path.join(tmp, "src/passes.py"), encoding="utf-8", newline="") as f:
        check("passes.py is restored byte for byte", f.read() == PASSES)
    gone = mu.Mutant("src/passes.py", 4, "    if months <= 99:", "    if months < 99:", "<= -> <", scope="reached")
    r3 = mu.run(tmp, PYTEST, is_src, recheck=[gone])
    check("a survivor whose line the fix changed is 'gone', never a kill",
          r3["mutants"][0].status == "gone" and r3["counted"] == 0, r3["mutants"][0].status)
    shutil.rmtree(tmp, ignore_errors=True)

    reuse_repo({"tests/test_passes.py": STRONG_PASSES})          # main already pins the helper
    r4 = mu.run(tmp, PYTEST, is_src, limit=4, reached_limit=4)
    check("a helper main's own tests already pin is not the branch's work: the WHOLE suite judges",
          r4["counted"] >= 3 and r4["survived"] == 0, [(m.line, m.status) for m in r4["mutants"]])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 4. wiring ==")
h = open(os.path.join(ROOT, "agents", "hephaestus", "agent.py"), encoding="utf-8").read()
fn = h[h.index("def _mutation_gaps"):h.index("def run_sandbox_command")]
check("the DoD runs it on a branch with source changes", "_mutation_gaps(\n" in h or "_mutation_gaps(" in h)
check("…under the project's policy", 'mode_for("completion.mutants_killed"' in fn)
check("…refusing up to MUTATION_TRIES times, then commenting the survivors on the PR",
      "MUTATION_TRIES" in fn and 'st["survivors"]' in fn and "_pr_comment(" in fn)
check("…re-running the SAME survivors after the fix, not a new sample", "recheck=" in fn)
check("…and a red baseline or a check that cannot run never blocks",
      'res["baseline_ok"] is False' in fn and "never blocks" in fn)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
