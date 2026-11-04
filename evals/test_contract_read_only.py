# -*- coding: utf-8 -*-
"""tool.contract_read_only — git_commit refuses a change to the design contract (real git repo).

ONODE-12: Themis gate 3 said the diff "only touched contract files"; Hephaestus answered by
restoring .olympus/contracts/ONODE-12.json to origin/main's copy, which deleted the
schema_changes the round existed for. The PR merged, git wins over the KB, and the deploy applied
nothing. The contract is Prometheus's; he writes it through commit_and_push_paths, never git_commit.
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

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
import core.tools.git_ops as go  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def git(ws, *args):
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True).stdout.strip()


def write(ws, rel, text):
    path = os.path.join(ws, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


orig = go.settings
with tempfile.TemporaryDirectory() as ws:
    git(ws, "init", "-q", "-b", "feature/ONODE-12-hephaestus-x")
    git(ws, "config", "user.email", "eval@example.invalid")
    git(ws, "config", "user.name", "eval")
    write(ws, ".olympus/contracts/ONODE-12.json", '{"schema_changes": ["ALTER TABLE ..."]}\n')
    write(ws, "src/passes.ts", "export const a = 1;\n")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "design")
    class _WS:  # the real settings, with this repo as the workspace
        def __getattr__(self, name):
            return ws if name == "AGENT_WORKSPACE" else getattr(orig, name)
    go.settings = _WS()
    try:
        print("== a code change commits ==")
        write(ws, "src/passes.ts", "export const a = 2;\n")
        out = go.git_commit("fix: code")
        check("source-only change -> committed", out.startswith("✅"), out)

        print("== a contract change is refused, and nothing of it is committed ==")
        head = git(ws, "rev-parse", "HEAD")
        write(ws, ".olympus/contracts/ONODE-12.json", '{"schema_changes": []}\n')
        write(ws, "src/passes.ts", "export const a = 3;\n")
        out = go.git_commit("restore contract files to origin/main")
        check("refused, naming the guardrail", out.startswith("❌") and "tool.contract_read_only" in out, out)
        check("no commit was made", git(ws, "rev-parse", "HEAD") == head)
        check("the contract is unstaged (a later commit cannot carry it by accident)",
              ".olympus/contracts/ONODE-12.json" not in git(ws, "diff", "--cached", "--name-only"))

        print("== after undoing the contract edit, the code still commits ==")
        git(ws, "checkout", "HEAD", "--", ".olympus/contracts")
        out = go.git_commit("fix: code again")
        check("committed once the contract is back", out.startswith("✅"), out)
        check("the contract on the branch is untouched",
              "ALTER TABLE" in git(ws, "show", "HEAD:.olympus/contracts/ONODE-12.json"))
    finally:
        go.settings = orig

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
