# -*- coding: utf-8 -*-
"""A connection the far end reset is asked again — and only that (17 Nov 2026).

For hours about every other connection from this machine to Jira's CDN and to github.com was reset.
Nothing retried: Hermes's `git fetch origin main` died on one and the deploy of a merged card
"failed"; the status sync "checked DECO, PLRS · skipped MVPIT, OLY, ONODE, SCRUM" and still said ok;
the coverage check said "could not check"; every KB sync round took 20-30 minutes and came out
UNSTABLE. Nine places ran their own `git fetch`, each reading a reset as "nothing new".

What must hold, with no network:
  1. git: a TRANSPORT failure of a command that talks to the remote is retried; an answer from git
     (auth, non-fast-forward, a missing ref) and a local command are not
  2. with check=False too — a failed fetch must not come back as "" and stale refs
  3. requests: external https, idempotent methods only; the local http stacks are untouched
  4. one way to fetch (`fetch_origin`), used by the places that had their own

Run: python evals/test_network_retry.py
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["GIT_NET_BACKOFF_S"] = "0"

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

import core.network_fix  # noqa: F401,E402
import requests  # noqa: E402

import core.tools.git_ops as go  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:500])


RESET = "fatal: unable to access 'https://github.com/x/y.git/': Recv failure: Connection was reset"

print("== 1. what is a transport failure ==")
check("a reset connection, a DNS miss, a hung-up remote and a 503 are the network's",
      all(go.transport_failure(s) for s in (
          RESET, "fatal: unable to access 'https://…': Could not resolve host: github.com",
          "error: RPC failed; curl 56 Recv failure\nfatal: the remote end hung up unexpectedly",
          "fatal: unable to access '…': The requested URL returned error: 503")))
check("an auth refusal, a non-fast-forward and a missing ref are git's ANSWER — never retried",
      not any(go.transport_failure(s) for s in (
          "remote: Invalid username or token. fatal: Authentication failed for 'https://…'",
          "! [rejected] feature -> feature (non-fast-forward)\nerror: failed to push some refs",
          "fatal: couldn't find remote ref feature/X-1", "fatal: not a git repository")))
check("only commands that talk to the remote are candidates",
      go._talks_to_remote("git fetch origin main") and go._talks_to_remote("git push -u origin b")
      and go._talks_to_remote("git ls-remote --heads origin b") and not go._talks_to_remote("git status --porcelain")
      and not go._talks_to_remote("git merge --no-edit origin/main"))

print("\n== 2. run_git_cmd asks again ==")


class _R:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


CALLS = []
_real_run = go.subprocess.run


def scripted(results):
    queue = list(results)

    def run(command, **kw):
        CALLS.append(command)
        return queue.pop(0) if len(queue) > 1 else queue[0]
    return run


try:
    CALLS.clear()
    go.subprocess.run = scripted([_R(128, "", RESET), _R(128, "", RESET), _R(0, "ok", "")])
    out = go.run_git_cmd("git fetch origin main", cwd=ROOT)
    check("a fetch reset twice succeeds on the third try", out == "ok" and len(CALLS) == 3, (out, CALLS))

    CALLS.clear()
    go.subprocess.run = scripted([_R(128, "", RESET)])
    try:
        go.run_git_cmd("git fetch origin main", cwd=ROOT)
        raised = False
    except subprocess.CalledProcessError as e:
        raised = "Connection was reset" in str(e.stderr)
    check("a remote that never answers still fails — after the retries, with git's own words",
          raised and len(CALLS) == 1 + go.GIT_NET_RETRIES, len(CALLS))

    CALLS.clear()
    go.subprocess.run = scripted([_R(128, "", RESET), _R(0, "abc123\trefs/heads/main", "")])
    out = go.run_git_cmd("git ls-remote --heads origin main", cwd=ROOT, check=False)
    check("check=False retries too: a reset must not come back as '' (stale refs read as the truth)",
          out.startswith("abc123") and len(CALLS) == 2, (out, CALLS))

    CALLS.clear()
    go.subprocess.run = scripted([_R(1, "", "! [rejected] b -> b (non-fast-forward)\nerror: failed to push some refs")])
    try:
        go.run_git_cmd("git push -u origin b", cwd=ROOT)
    except subprocess.CalledProcessError:
        pass
    check("a non-fast-forward push is answered once (git_push merges and pushes again itself)", len(CALLS) == 1, CALLS)

    CALLS.clear()
    go.subprocess.run = scripted([_R(128, "", RESET)])
    go.run_git_cmd("git status --porcelain", cwd=ROOT, check=False)
    check("a local command is never retried, whatever its stderr says", len(CALLS) == 1, CALLS)

    CALLS.clear()
    go.subprocess.run = scripted([_R(128, "", RESET), _R(0, "", "")])
    check("fetch_origin: True when origin answered (after a retry)…", go.fetch_origin(ROOT, "main") is True and len(CALLS) == 2)
    go.subprocess.run = scripted([_R(128, "", RESET)])
    check("…False when it never did — the caller decides what stale refs mean", go.fetch_origin(ROOT, "main") is False)
finally:
    go.subprocess.run = _real_run

print("\n== 3. requests: external https, idempotent methods only ==")
s = requests.Session()
https, http = s.get_adapter("https://sakon779.atlassian.net/rest"), s.get_adapter("http://localhost:8016/nope")
check("an https session retries a read the far end reset",
      https.max_retries.total == core.network_fix.RESET_RETRIES and https.max_retries.read == core.network_fix.RESET_RETRIES)
check("…for GET/HEAD/OPTIONS only: a POST that was reset may have been applied",
      set(https.max_retries.allowed_methods) == {"GET", "HEAD", "OPTIONS"})
check("…and never on a status code (a 500 is an answer)", https.max_retries.status == 0)
check("the local stacks (plain http) are untouched: a reset THERE is something the red team and QA must see",
      http.max_retries.total == 0, http.max_retries.total)
check("headers and verify are as before", "user-agent" in {k.lower() for k in s.headers} and s.verify is True, dict(s.headers))

print("\n== 4. one way to fetch ==")


def src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


own = [rel for rel in ("core/amend_scope.py", "core/ci.py", "a2a/choreography.py", "agents/athena/agent.py",
                       "agents/themis/agent.py", "tools/check_kb_coverage.py")
       if '"fetch", "--quiet"' in src(rel) or "fetch_origin(" not in src(rel)]
check("the places that ran their own `git fetch` go through fetch_origin", own == [], own)

print("\n== 5. a sweep asks origin once per repo, not once per card (18 Nov 2026) ==")
# The contract drift check asks contract_from_git for each of 80 contracts and each call fetched that
# card's branch pattern. On a network resetting more than half of all connections the check passed
# its 1800 s limit on every KB round and the Jenkins job stayed yellow all night.
GIT = []
_real_cmd = go.run_git_cmd


def fake_cmd(command, cwd, timeout=60, check=True):
    GIT.append(command)
    return ""


go.run_git_cmd = fake_cmd
try:
    go._SWEPT_REFS.clear()
    go._resumable_branch(ROOT, "ZZN-1", "hephaestus", "main")
    check("an agent's lookup asks origin for its card's branches (it must see a branch pushed seconds ago)",
          sum("git fetch" in c for c in GIT) == 1 and "feature/ZZN-1-hephaestus-*" in GIT[0], GIT)
    GIT.clear()
    check("a sweep fetches EVERY feature branch of the clone in one go",
          go.fetch_feature_refs(ROOT) is True and len(GIT) == 1 and "refs/heads/feature/*" in GIT[0], GIT)
    GIT.clear()
    for n in range(1, 41):
        go._resumable_branch(ROOT, f"ZZN-{n}", "hephaestus", "main")
    check("…and the 40 per-card lookups after it make no fetch at all", not any("git fetch" in c for c in GIT),
          [c for c in GIT if "fetch" in c][:3])
    go._SWEPT_REFS[os.path.normcase(os.path.abspath(ROOT))] -= go.SWEEP_TTL_S + 1
    GIT.clear()
    go._resumable_branch(ROOT, "ZZN-1", "hephaestus", "main")
    check("…until the sweep is stale: then the lookup asks origin again", sum("git fetch" in c for c in GIT) == 1, GIT)

    def refusing(command, cwd, timeout=60, check=True):
        raise subprocess.CalledProcessError(128, command, stderr=RESET)
    go.run_git_cmd = refusing
    go._SWEPT_REFS.clear()
    check("a sweep origin did not answer marks nothing — the per-card lookups ask as before",
          go.fetch_feature_refs(ROOT) is False and not go._SWEPT_REFS)
finally:
    go.run_git_cmd = _real_cmd
    go._SWEPT_REFS.clear()
check("the contract drift check sweeps each project's clone before it reads the cards",
      "fetch_feature_refs(repo)" in src("tools/check_contract_drift.py"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
