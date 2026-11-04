# -*- coding: utf-8 -*-
"""Gate 3 reads the SOURCE first; lockfile hunks never fill the reviewer's budget (real git).

ONODE-14 and ONODE-15 were both rejected by gate 3 as "source hunks truncated — cannot verify":
the diff was capped from the end in path order, and a 600-line package-lock.json plus long test
files came before src/. Each rejection cost a whole Hephaestus round.
"""
import os
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["HEPHAESTUS_STACK"] = "node-ts"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
import a2a.choreography as ch  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


def write(ws, rel, text):
    p = os.path.join(ws, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8").write(text)


with tempfile.TemporaryDirectory() as tmp:
    bare, ws = os.path.join(tmp, "o.git"), os.path.join(tmp, "w")
    git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
    git(tmp, "clone", "-q", bare, ws)
    write(ws, "README.md", "x\n")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "init")
    git(ws, "push", "-q", "origin", "main")
    git(ws, "checkout", "-q", "-b", "feature/X-1")
    write(ws, "package-lock.json", "\n".join(f'  "pkg{i}": "1.0.{i}",' for i in range(3000)))
    write(ws, "tests/a.test.ts", "\n".join(f"it('case {i}', () => {{}});" for i in range(50)))
    write(ws, "src/breaker.ts", "export const THRESHOLD = 5; // the change under review\n")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "work")
    patch = ch._ordered_patch(ws, "origin/main")
    i_src, i_test = patch.find("src/breaker.ts"), patch.find("tests/a.test.ts")
    check("the source file comes before the tests", 0 <= i_src < i_test, (i_src, i_test))
    check("the lockfile is named but its 3000 lines are not in the patch",
          "package-lock.json" in patch and "pkg2999" not in patch and "hunks omitted" in patch)
    check("the change itself is there in full", "THRESHOLD = 5" in patch)
    check("every file still has its 'diff --git' header (Themis's SCOPE line reads them)",
          patch.count("diff --git a/") == 3, patch.count("diff --git a/"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
