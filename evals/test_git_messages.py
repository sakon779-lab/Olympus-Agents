# -*- coding: utf-8 -*-
"""A commit message and a PR body reach git/GitHub WHOLE (10 Nov 2026).

Found while building the human review queue: every PR an agent opened carried only the first
line of its body (qa#310: '## What'; app PR bodies were 10 characters) and every agent commit
only its subject. `git commit -m "<message>"` and `gh pr create --body "<body>"` went through
`shell=True`, and on Windows the command ends at the first newline. The person reviewing after
an AI merge had no description to read. Now both go through a file (`git commit -F`,
`gh pr create --body-file`) and an argument list (no shell). Real git on a temp repo; gh stubbed.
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
os.environ["A2A_CHOREOGRAPHY"] = "off"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"
from core.tools import git_ops as g  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:400]}")


MSG = ('test(ONODE-53): automate GET /web/buy "restyle" suite\n\n'
       'One Playwright test per approved CSV row.\n- TC-001: invalid link ไทย & $HOME `tick` %PATH%\n')

d = tempfile.mkdtemp(prefix="gitmsg_")
for args in (["init", "-q", "-b", "main", d], ["-C", d, "config", "user.email", "t@t"],
             ["-C", d, "config", "user.name", "t"]):
    subprocess.run(["git"] + args, check=True)
with open(os.path.join(d, "a.txt"), "w") as f:
    f.write("x")

print("\n== git_commit keeps the whole message ==")
type(settings).AGENT_WORKSPACE = property(lambda self: d)
out = g.git_commit(MSG)
got = subprocess.run(["git", "-C", d, "log", "-1", "--format=%B"], capture_output=True, text=True,
                     encoding="utf-8").stdout
check("git_commit reports success", out.startswith("✅ Committed"), out)
check("the commit carries every line, quotes, Thai and shell characters untouched",
      got.strip() == MSG.strip(), got)
check("no message file is left behind",
      not [n for n in os.listdir(tempfile.gettempdir()) if n.startswith("olympus_msg_")])

print("\n== create_pr sends the body as a file, the title as one argument ==")
BODY = "## What\n\nPlaywright acceptance suite for **ONODE-53**.\n\n| Rows | Kind |\n|---|---|\n| TC-001 | API |\n"
seen = {}
_orig_run, _orig_git = g._run_args, g.run_git_cmd


def fake_run(args, cwd, timeout=60):
    if args[:3] == ["gh", "pr", "create"]:
        seen["args"] = list(args)
        with open(args[args.index("--body-file") + 1], encoding="utf-8") as f:
            seen["body"] = f.read()
        return "https://github.com/x/y/pull/1\n"
    return _orig_run(args, cwd, timeout)


g._run_args = fake_run
g.run_git_cmd = lambda cmd, cwd=None, **kw: "abc123 a commit\n" if "git log --oneline" in cmd else (
    "feature/ONODE-53-Artemis-x" if "branch --show-current" in cmd else "")
import shutil as _sh  # noqa: E402
_which = _sh.which
g.shutil.which = lambda name: "gh"
try:
    out = g.create_pr('test(ONODE-53): "restyle" suite', BODY)
    check("create_pr reports the PR", "PR Created" in out and "pull/1" in out, out)
    check("the body reaches gh whole, through --body-file", seen.get("body") == BODY, seen.get("body"))
    a = seen.get("args") or []
    check("the title is one argument, quotes kept, no --body on the command line",
          "--title" in a and a[a.index("--title") + 1] == 'test(ONODE-53): "restyle" suite' and "--body" not in a, a)
finally:
    g._run_args, g.run_git_cmd, g.shutil.which = _orig_run, _orig_git, _which

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
