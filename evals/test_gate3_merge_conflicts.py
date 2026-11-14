# -*- coding: utf-8 -*-
"""Gate 3 auto-merge meets a conflicting branch (a2a.choreography._resolve_contract_conflicts,
7 Nov 2026). ONODE-29 r6: Themis approved PR #35, GitHub answered "Pull Request has merge
conflicts" — on the card's own .olympus/contracts/ONODE-29.json/.md alone — and the chain paused
for a person with "merge manually".

  1. a conflict in the card's OWN contract files resolves to the branch's version (the revision is
     newer by construction), the merge commit is pushed, nothing else changes
  2. a conflict anywhere else aborts the merge, names the files, leaves the tree clean — the coder's
  3. no conflict at all = a plain merge, pushed
  4. the handler: an approved review whose merge failed on an unresolvable conflict becomes
     code.rejected with the files; any other merge failure stays code.approved (a person merges)

Real git on a temp bare remote; no LLM, no network, no GitHub. Run: python evals/test_gate3_merge_conflicts.py
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def write(ws, rel, text):
    p = os.path.join(ws, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def fresh_repo(other_conflict=False, no_conflict=False):
    """bare origin + a clone on feature/ONODE-29-hephaestus-design-r2; main moved on after the
    branch point, touching the card's contract (and, optionally, a source file)."""
    root = tempfile.mkdtemp(prefix="gate3_")
    bare = os.path.join(root, "origin.git")
    git(root, "init", "--bare", "-q", bare)
    ws = os.path.join(root, "ws")
    git(root, "clone", "-q", bare, ws)
    git(ws, "config", "user.email", "t@t"); git(ws, "config", "user.name", "t")
    git(ws, "checkout", "-q", "-b", "main")
    write(ws, ".olympus/contracts/ONODE-29.json", '{"ticket": "ONODE-29", "v": 1}\n')
    write(ws, ".olympus/contracts/ONODE-29.md", "# v1\n")
    write(ws, "src/app.ts", "export const a = 1;\n")
    git(ws, "add", "-A"); git(ws, "commit", "-q", "-m", "base"); git(ws, "push", "-q", "-u", "origin", "main")
    git(ws, "checkout", "-q", "-b", "feature/ONODE-29-hephaestus-design-r2")
    if not no_conflict:
        write(ws, ".olympus/contracts/ONODE-29.json", '{"ticket": "ONODE-29", "v": 3, "modifies": {"cases": ["TC-007"]}}\n')
        write(ws, ".olympus/contracts/ONODE-29.md", "# v3 — the revision\n")
    write(ws, "tests/binding.test.ts", "test('x', () => {});\n")
    if other_conflict:
        write(ws, "src/app.ts", "export const a = 3;\n")
    git(ws, "add", "-A"); git(ws, "commit", "-q", "-m", "revision r3"); git(ws, "push", "-q", "-u", "origin", "feature/ONODE-29-hephaestus-design-r2")
    # main moves on (PR #33 landed): the contract on main is the r1 version, plus other work
    git(ws, "checkout", "-q", "main")
    if not no_conflict:
        write(ws, ".olympus/contracts/ONODE-29.json", '{"ticket": "ONODE-29", "v": 2}\n')
        write(ws, ".olympus/contracts/ONODE-29.md", "# v2 — merged PR #33\n")
    if other_conflict:
        write(ws, "src/app.ts", "export const a = 2;\n")
    write(ws, "docker-compose.qa.yml", "services: {}\n")
    git(ws, "add", "-A"); git(ws, "commit", "-q", "-m", "main moved on"); git(ws, "push", "-q", "origin", "main")
    git(ws, "checkout", "-q", "feature/ONODE-29-hephaestus-design-r2")
    return ws, bare


import a2a.choreography as ch  # noqa: E402

print("== 1. the card's own contract files: the branch's version wins, merge pushed ==")
ws, bare = fresh_repo()
ok, note = ch._resolve_contract_conflicts(ws, "ONODE-29", "feature/ONODE-29-hephaestus-design-r2")
check("resolved and pushed", ok and "kept the branch's version" in note and ".olympus/contracts/ONODE-29.json" in note, (ok, note))
from core.contract_store import contract_path_in  # noqa: E402
with open(contract_path_in(ws, "ONODE-29"), encoding="utf-8") as f:
    txt = f.read()
check("the contract is the revision's (v3), not main's (v2)", '"v": 3' in txt and "modifies" in txt, txt)
check("main's other work came in (the compose file) and the tree is clean",
      os.path.isfile(os.path.join(ws, "docker-compose.qa.yml")) and git(ws, "status", "--porcelain") == "")
check("origin's branch carries the merge (no unpushed commits)", git(ws, "log", "--oneline", "@{u}..HEAD") == "")
check("origin/main is an ancestor now — GitHub would merge it clean",
      git(ws, "merge-base", "--is-ancestor", "origin/main", "HEAD") == "")

print("\n== 2. a conflict outside the contract: aborted, named, clean ==")
ws, bare = fresh_repo(other_conflict=True)
head = git(ws, "rev-parse", "HEAD")
ok, note = ch._resolve_contract_conflicts(ws, "ONODE-29", "feature/ONODE-29-hephaestus-design-r2")
check("refused, naming src/app.ts and the rebase", not ok and "src/app.ts" in note and "rebase" in note, (ok, note))
check("the merge was aborted: same HEAD, clean tree, no MERGE_HEAD",
      git(ws, "rev-parse", "HEAD") == head and git(ws, "status", "--porcelain") == ""
      and not os.path.exists(os.path.join(ws, ".git", "MERGE_HEAD")))

print("\n== 3. nothing conflicts: a plain merge, pushed ==")
ws, bare = fresh_repo(no_conflict=True)
ok, note = ch._resolve_contract_conflicts(ws, "ONODE-29", "feature/ONODE-29-hephaestus-design-r2")
check("merged and pushed with no contract note", ok and "kept the branch" not in note and git(ws, "log", "--oneline", "@{u}..HEAD") == "", (ok, note))

print("\n== 4. the handler: unresolvable conflict → code.rejected; other failure → code.approved ==")
import agents.themis.agent as th  # noqa: E402
import core.tools.repo_gates as rg  # noqa: E402
_orig = (ch._hephaestus_diff, th.review_code, th.advance_card, rg.run_repo_gates, ch._comment_on_hephaestus_pr,
         ch._merge_hephaestus_pr, settings.gate3_mode_for)
ch._hephaestus_diff = lambda key: "diff --git a/x b/x"
th.review_code = lambda key, diff: {"verdict": "APPROVE", "summary": "fine", "gaps": []}
th.advance_card = lambda key, stage: {"success": True}
ch._comment_on_hephaestus_pr = lambda key, body: True
type(settings).gate3_mode_for = lambda self, key: "auto"
import a2a.choreography as _c
_rg = _c.run_repo_gates if hasattr(_c, "run_repo_gates") else None
try:
    import core.tools.repo_gates as _rgm
    _rgm.run_repo_gates = lambda ws, **kw: {"ok": True, "declared": True, "results": []}
    ch._merge_hephaestus_pr = lambda key: ch._MERGE_FAILURE.__setitem__(key, "conflicts with origin/main outside the card's contract: ['src/app.ts'] — rebase the branch onto origin/main and resolve them") or False
    out = ch.on_code_ready_review({"payload": {"issue_key": "ONODE-29", "revision": 0}})
    check("an approved review whose merge failed on an unresolvable conflict → code.rejected naming the file",
          out and out[0]["type"] == "code.rejected" and "src/app.ts" in out[0]["payload"]["gaps"][0], out)
    ch._merge_hephaestus_pr = lambda key: ch._MERGE_FAILURE.__setitem__(key, "GraphQL: something else") or False
    out = ch.on_code_ready_review({"payload": {"issue_key": "ONODE-29", "revision": 0}})
    check("any other merge failure stays code.approved for a person, with the reason",
          out and out[0]["type"] == "code.approved" and "something else" in out[0]["payload"]["summary"], out)
    ch._merge_hephaestus_pr = lambda key: True
    out = ch.on_code_ready_review({"payload": {"issue_key": "ONODE-29", "revision": 0}})
    check("a merge that lands is code.merged as before", out and out[0]["type"] == "code.merged")
finally:
    ch._hephaestus_diff, th.review_code, th.advance_card = _orig[0], _orig[1], _orig[2]
    _rgm.run_repo_gates = _orig[3]
    ch._comment_on_hephaestus_pr, ch._merge_hephaestus_pr = _orig[4], _orig[5]
    type(settings).gate3_mode_for = _orig[6]

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
