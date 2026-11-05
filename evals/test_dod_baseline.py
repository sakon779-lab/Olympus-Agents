# -*- coding: utf-8 -*-
"""Hephaestus's Definition of Done must judge the round's OWN work — against origin/main, with raw
git, and with a PR check that can actually fail (PLRS-50, 1 Nov 2026).

What the live PLRS-50 round showed: a round with zero work of its own passed as an
"infrastructure task". Three bugs stacked in one gate:
  1. the diff came through run_sandbox_command, which prefixes "✅ Command Success:" — so the
     changed-file list was NEVER empty and "No file changes" could not fire
  2. it diffed against the LOCAL main, which sat 2 commits behind origin; those commits (today's
     contract migration) read as the agent's changes
  3. the PR check looked for gh's tty text "no open pull requests" in that same wrapped output,
     which is never empty — so "NO PR found" could not fire either
And a card that is genuinely already on main had no honest way to finish.

This eval builds a real git origin with a stale local main and drives the REAL loop:
  - _branch_changes ignores the stale main's commits and sees only the branch's own files
  - zero diff + an ordinary summary → REJECTED, and the message names the honest exit
  - zero diff + "NOTHING TO DELIVER:" → the round ends with that verdict (no PR expected)
  - real work but no open PR → REJECTED · with an open PR → accepted
  - _open_pr_count: GitHub unreachable = None (not blocking), never a silent "0"

    python evals/test_dod_baseline.py
"""
import io
import os
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="dod_eval_ckpt_")

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


def commit(cwd, rel, text, msg):
    full = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    io.open(full, "w", encoding="utf-8").write(text)
    git(cwd, "add", rel)
    git(cwd, "commit", "-q", "-m", msg)


# ── a real origin whose main moves on after the workspace cloned it ─────────────────────────
tmp = tempfile.mkdtemp(prefix="dod_eval_")
bare = os.path.join(tmp, "app.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
seed = os.path.join(tmp, "seed")
git(tmp, "clone", "-q", bare, seed)
commit(seed, "src/app.py", "APP = 1\n", "init")
git(seed, "push", "-q", "origin", "main")
ws = os.path.join(tmp, "ws")
git(tmp, "clone", "-q", bare, ws)                       # local main = init
commit(seed, ".olympus/contracts/PLRS-50.json", "{}\n", "contracts moved into the repo")
commit(seed, ".olympus/contracts/PLRS-51.json", "{}\n", "another")
git(seed, "push", "-q", "origin", "main")               # origin/main is now 2 ahead
git(ws, "fetch", "-q", "origin")
git(ws, "checkout", "-q", "-b", "feature/PLRS-50-hephaestus-manual_x", "origin/main")

from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Hephaestus"
import agents.hephaestus.agent as ha  # noqa: E402

print("== 1. the diff is the branch's own work, against origin/main ==")
stale = git(ws, "diff", "--name-only", "main...HEAD").splitlines()
check("(the old diff against the stale LOCAL main blames the agent for 2 contract files)",
      sorted(stale) == [".olympus/contracts/PLRS-50.json", ".olympus/contracts/PLRS-51.json"], stale)
check("_branch_changes: no work of its own = empty", ha._branch_changes(ws) == [], ha._branch_changes(ws))
wrapped = ha.run_sandbox_command("git diff --name-only origin/main...HEAD", cwd=ws)
check("(and the wrapped output is never empty — the other half of the old bug)",
      wrapped.strip() != "" and "Command Success" in wrapped, wrapped)

print("\n== 2. _open_pr_count cannot fail silently ==")
real_run = ha.subprocess.run
try:
    for rc, out, want in ((0, "0\n", 0), (0, "2\n", 2), (1, "", None), (0, "", None)):
        ha.subprocess.run = lambda *a, rc=rc, out=out, **k: types.SimpleNamespace(returncode=rc, stdout=out, stderr="")
        check(f"gh rc={rc} out={out.strip()!r} → {want}", ha._open_pr_count(ws, "b") == want)

    def no_gh(*a, **k):
        raise FileNotFoundError("gh")
    ha.subprocess.run = no_gh
    check("no gh on the machine → None (unknown), not 0", ha._open_pr_count(ws, "b") is None)
finally:
    ha.subprocess.run = real_run

print("\n== 3. the real loop: zero diff, honest exit, PR required ==")
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
ha.run_repo_gates = lambda workspace: {"ok": True, "results": []}
PRS = {"n": 0}
ASKED = []                      # which branch the DoD asked GitHub about


def fake_prs(workspace, branch):
    ASKED.append(branch)
    return PRS["n"]


ha._open_pr_count = fake_prs
script, seen = [], []


def llm(history, **kw):
    # whole history: a budget nudge may follow the rejection in the same turn
    seen.append(chr(10).join(str(m.get("content", "")) for m in history[1:]))
    return script.pop(0)


ha.query_qwen_with_retry = llm
script[:] = ['{"action": "task_complete", "args": {"summary": "Done, all good."}}',
             '{"action": "task_complete", "args": {"summary": "NOTHING TO DELIVER: PLRS-50 is already on '
             'origin/main (src/routers/push_subscriptions.py); its tests pass."}}']
out = ha.run_hephaestus_task("Implement PLRS-50 in the repo.", job_id="dod_eval_1", max_steps=6)
check("zero diff + ordinary summary was REJECTED, naming the honest exit",
      any("NO changes compared to origin/main" in s and "NOTHING TO DELIVER:" in s for s in seen), seen[-1][:300])
check("zero diff + NOTHING TO DELIVER ends the round with that verdict",
      str(out).startswith("ℹ️ NOTHING TO DELIVER — NOTHING TO DELIVER: PLRS-50"), out)

commit(ws, "src/push.py", "PUSH = 1\n", "PLRS-50: real work")
check("_branch_changes now sees only the branch's file", ha._branch_changes(ws) == ["src/push.py"],
      ha._branch_changes(ws))
seen.clear()
script[:] = ['{"action": "task_complete", "args": {"summary": "Implemented."}}',
             '{"action": "task_complete", "args": {"summary": "NOTHING TO DELIVER: trying the exit with real work"}}']
PRS["n"] = 0
out = ha.run_hephaestus_task("Implement PLRS-50 in the repo.", job_id="dod_eval_2", max_steps=2)
check("real work but no open PR → REJECTED", any("NO Pull Request (PR) found" in s for s in seen), seen[-1:])
check("the honest exit is not available when the branch HAS work", not str(out or "").startswith("ℹ️ NOTHING"),
      out)

script[:] = ['{"action": "task_complete", "args": {"summary": "Implemented, PR open."}}']
PRS["n"] = 1
seen.clear()
out = ha.run_hephaestus_task("Implement PLRS-50 in the repo.", job_id="dod_eval_3", max_steps=2)
check("real work + an open PR → accepted", not any("REJECTED" in s for s in seen) and not script,
      (seen, script))
check("GitHub is asked about the PLAIN branch name (ONODE-1: it got '✅ Command Success:\\n…')",
      ASKED and all(b == "feature/PLRS-50-hephaestus-manual_x" for b in ASKED), ASKED)

print("\n== 4. the same DoD rejection 3× ends the round (ONODE-1 looped 11× to max_steps) ==")
PRS["n"] = 0
script[:] = ['{"action": "task_complete", "args": {"summary": "PR open: #1"}}'] * 5
out = ha.run_hephaestus_task("Implement PLRS-50 in the repo.", job_id="dod_eval_4", max_steps=6)
check("ended after the 3rd identical rejection, not at max_steps",
      str(out).startswith("❌ Stalled at the Definition of Done") and len(script) == 2, (out, len(script)))
check("…naming the check that keeps refusing", "NO Pull Request (PR) found" in str(out), out)

print("\n== 5. a contract revision of delivered code is not 'tests-only' (ONODE-12, 5 Nov 2026) ==")
# the code shipped in an earlier PR; this round's branch carries the revised contract and a test
# that cites the revised obligations — no source. The tests-only rule refused ONODE-12 8× to
# max_steps. The branch's deliverable is the contract's PR.
import subprocess as _sp
_sp.run(["git", "checkout", "-q", "-B", "feature/PLRS-50-hephaestus-design-r2", "origin/main"], cwd=ws, check=True)
commit(ws, ".olympus/contracts/PLRS-50.json", '{"ticket": "PLRS-50", "modifies": {"cases": ["TC-001"]}}\n',
       "Design(PLRS-50): revision")
commit(ws, "tests/test_push_cites.py", "def test_w1():  # [W1]\n    assert True\n", "cite the revised obligations")
check("the branch changes the contract and a test, no source",
      sorted(ha._branch_changes(ws)) == [".olympus/contracts/PLRS-50.json", "tests/test_push_cites.py"],
      ha._branch_changes(ws))
PRS["n"] = 1
ASKED.clear()
seen.clear()
script[:] = ['{"action": "task_complete", "args": {"summary": "Contract revision: code already on main; test cites W1; PR open."}}']
out = ha.run_hephaestus_task("Implement PLRS-50 in the repo.", job_id="dod_eval_5", max_steps=2)
check("not refused as tests-only; the round finishes with its result",
      not any("TEST files but NO source" in s for s in seen) and str(out).startswith("✅ MISSION ACCOMPLISHED"),
      (seen[-1:], out))
check("...the open PR was still required (GitHub asked about this branch)",
      ASKED == ["feature/PLRS-50-hephaestus-design-r2"], ASKED)

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
