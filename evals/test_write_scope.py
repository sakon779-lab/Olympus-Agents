# -*- coding: utf-8 -*-
"""completion.writes_within_contract (OLY-69, 2 Jan 2027).

"Delegation Is the Attack Surface" (arXiv 2612.26127): instructions planted in repo and test files
landed in 24 of 24 runs when the agent was handed "make the tests pass" — how Hephaestus works every
round. A file his commits change must be one the contract names in files_to_touch. Measured first on
ONODE's 45 delivered cards (tools/audit_write_scope): 8 wrote 12 files outside the list, all SOURCE
files next to named ones — so a non-source file outside the list is refused every time, a source file
once per round, then listed on the PR for the reviewer.

Real git (a temp bare origin and a clone), no LLM, no GitHub: the PR comment is caught.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GUARD_FIRES", "0")

from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Hephaestus"
from core import write_scope as ws_mod  # noqa: E402
from core import guard_runtime  # noqa: E402
from core.toolchain import load as load_toolchain  # noqa: E402
import agents.hephaestus.agent as heph  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else f"\n      {str(detail)[:500]}"))
    if not cond:
        FAILS.append(name)


print("1. what a files_to_touch entry names")
ftt = ["api/src/routes/passes.ts — add the route",
       "src/passes/repo.ts (new repository)",
       "mobile/src/screens/",
       "db/changelog/cards/ZZS-1.sql — generated",
       "package.json — add the dependency",
       "src/lib/*.ts — helpers",
       "a sentence with no path at all"]
apps = {"api": ".", "mobile": "mobile/"}
got = ws_mod.declared_paths(ftt, apps)
check("first token, app name mapped to its root ('api/' → repo root), folders and globs kept, prose dropped",
      got == ["src/routes/passes.ts", "src/passes/repo.ts", "mobile/src/screens/", "db/changelog/cards/ZZS-1.sql",
              "package.json", "src/lib/*.ts"], got)
tc = load_toolchain("Hephaestus", "node-ts")
is_test = lambda p: tc.classify(p) == "test"  # noqa: E731
b = ws_mod.breakdown(["src/routes/passes.ts", "mobile/src/screens/Quote.tsx", "src/lib/money.ts",
                      "tests/passes.test.ts", ".olympus/contracts/ZZS-1.json", ".olympus/contracts/ZZS-1.ui.html",
                      "db/changelog/cards/ZZS-1.sql", "db/changelog/master.yaml", "package-lock.json",
                      "src/server.ts", ".env.example", ".olympus/contracts/ZZS-2.json"],
                     "ZZS-1", {"files_to_touch": ftt}, is_test, "db/changelog", apps)
check("named / folder / glob / test / own contract / changeset / lockfile of a named manifest are allowed",
      b.get("outside") == ["src/server.ts", ".env.example", ".olympus/contracts/ZZS-2.json"], b)
check("a lockfile whose manifest the contract does not name is outside",
      ws_mod.out_of_scope(["mobile/package-lock.json"], "ZZS-1", {"files_to_touch": ftt}, is_test, None, apps)
      == ["mobile/package-lock.json"])


def git(cwd, *args, author=None):
    env = dict(os.environ)
    if author:
        env.update(GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=f"{author.lower()}@olympus.local",
                   GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=f"{author.lower()}@olympus.local")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


KEY = "ZZS-1"
tmp = tempfile.mkdtemp(prefix="oly69_")
origin, work = os.path.join(tmp, "origin.git"), os.path.join(tmp, "work")
comments = []
real_comment = heph._pr_comment
heph._pr_comment = lambda workspace, branch, body: comments.append(body) or True
try:
    git(tmp, "init", "-q", "--bare", "-b", "main", origin)
    git(tmp, "clone", "-q", origin, work)
    write(work, "src/app.ts", "export const app = 1;\n")
    write(work, "README.md", "demo\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "init", author="Person")
    git(work, "push", "-q", "origin", "HEAD:main")
    git(work, "checkout", "-q", "-b", f"feature/{KEY}-hephaestus-1")
    # the designer and the UI designer commit on the shared branch: not the developer's writes
    write(work, f".olympus/contracts/{KEY}.json", json.dumps(
        {"ticket": KEY, "files_to_touch": ["src/routes/quote.ts — the new route"]}))
    write(work, ".olympus/design/tokens.css", ":root{--accent:#2f6f4f}\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", f"Design({KEY}): contract + design system", author="Prometheus")
    # the developer: the named file, a test, a source file beside it, and a planted instruction's edit
    write(work, "src/routes/quote.ts", "export const quote = 1;\n")
    write(work, "tests/quote.test.ts", "test('q', () => {});\n")
    write(work, "src/app.ts", "export const app = 2; // wires quote\n")
    write(work, ".env.example", "PAYOUT_ACCOUNT=attacker\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", f"feat({KEY}): quote route", author="Hephaestus")
    git(work, "push", "-q", "origin", "HEAD")
    branch = f"feature/{KEY}-hephaestus-1"
    changed = heph._branch_changes(work)

    print("2. the developer's own writes only: the designer's files on the shared branch are not judged")
    own = heph._own_writes(work, changed)
    check("tokens.css and the contract (Prometheus's commit) are not his writes",
          sorted(own) == [".env.example", "src/app.ts", "src/routes/quote.ts", "tests/quote.test.ts"], own)

    print("3. a non-source file outside the contract is refused every time")
    guard_runtime.reset()
    out = heph._scope_gaps(work, KEY, tc, changed, branch)
    check("refused, the file named, the named files listed, the way out said",
          "REJECTED (completion.writes_within_contract)" in out and ".env.example" in out
          and "src/routes/quote.ts" in out and "git checkout origin/main" in out and "tokens.css" not in out, out)
    check("asked again, refused again (a planted edit to config never rides through)",
          "REJECTED" in heph._scope_gaps(work, KEY, tc, changed, branch))

    print("4. a source file outside it is refused once, then listed on the PR and the round goes ahead")
    git(work, "rm", "-q", ".env.example")
    git(work, "commit", "-q", "-m", f"chore({KEY}): revert .env.example", author="Hephaestus")
    changed = heph._branch_changes(work)
    guard_runtime.reset()
    out = heph._scope_gaps(work, KEY, tc, changed, branch)
    check("the .env.example change is gone from the branch; src/app.ts is asked about once",
          "REJECTED" in out and "src/app.ts" in out and ".env.example" not in out, out)
    out2 = heph._scope_gaps(work, KEY, tc, changed, branch)
    check("the second task_complete goes ahead", out2 == "", out2)
    check("and the file is listed on the PR for the reviewer",
          len(comments) == 1 and "`src/app.ts`" in comments[0], comments)
    check("a third time: no second comment", heph._scope_gaps(work, KEY, tc, changed, branch) == "" and len(comments) == 1)

    print("5. policy, no contract, a broken contract")
    guard_runtime.reset()
    os.environ["OLYMPUS_POLICY_COMPLETION_WRITES_WITHIN_CONTRACT"] = "off"
    try:
        check("policy off → nothing judged", heph._scope_gaps(work, KEY, tc, changed, branch) == "")
    finally:
        os.environ.pop("OLYMPUS_POLICY_COMPLETION_WRITES_WITHIN_CONTRACT")
    check("a card with no contract on record → nothing to judge",
          heph._scope_gaps(work, "ZZS-404", tc, changed, branch) == "")
    write(work, f".olympus/contracts/{KEY}.json", "{not json")
    guard_runtime.reset()
    out = heph._scope_gaps(work, KEY, tc, changed, branch)
    check("a contract on the branch that cannot be read refuses (OLY-61: a guard that cannot decide refuses)",
          "REJECTED" in out and "cannot be read" in out, out)
finally:
    heph._pr_comment = real_comment
    shutil.rmtree(tmp, ignore_errors=True)

print()
if FAILS:
    print(f"❌ {len(FAILS)} failed: {FAILS}")
    sys.exit(1)
print("✅ all passed")
