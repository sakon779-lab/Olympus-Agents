# -*- coding: utf-8 -*-
"""A card that says it waits on something points at it, and the pointer opens (core/blocked_by.py).

MVPIT-85 (27 Aug 2026): "blocked on the payment gateway" sent the reader to the merchant account;
the blocker was a business decision at plan.md:586-590. The sentence could not be checked, so the
claim moved into a field whose evidence a machine opens. No LLM, no network: readers are injected,
and the default git reader runs against a real temp repo.

Run: python evals/test_blocked_by.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import core.blocked_by as bb  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


FILES = {"docs/plan.md": "\n".join(f"line {i}" for i in range(1, 601))}
world = dict(read_file=FILES.get, card_exists=lambda k: k in {"ONODE-16", "OLY-47"},
             commit_exists=lambda s: s.startswith("abc1234"), url_ok=lambda u: "good" in u)


def run(blocked):
    return bb.problems({"ticket": "ZZB-1", "blocked_by": blocked}, **world)


print("== 1. only a card that declares itself blocked is asked ==")
check("no blocked_by → nothing asked", bb.problems({"ticket": "ZZB-1"}, **world) == [])
check("an empty blocked_by → nothing asked", run([]) == [] and run(None) == [])

print("\n== 2. every entry says why and where ==")
got = run([{"reason": "decide company vs individual first"}])
check("no evidence is refused, and the refusal says what a pointer looks like",
      len(got) == 1 and "no `evidence`" in got[0] and "file:lines" in got[0], got)
got = run([{"evidence": "docs/plan.md:586-590"}])
check("no reason is refused", len(got) == 1 and "no `reason`" in got[0], got)
check("a bare string is not an entry", "must be" in run(["waiting on the gateway"])[0])

print("\n== 3. evidence is opened ==")
ok = {"reason": "r"}
check("a file with lines that exist opens", run([{**ok, "evidence": "docs/plan.md:586-590"}]) == [])
check("…a single line and #L ranges too",
      run([{**ok, "evidence": ["docs/plan.md:12", "docs/plan.md#L3-L9"]}]) == [])
got = run([{**ok, "evidence": "docs/plan.md:586-990"}])
check("lines past the end of the file are refused", len(got) == 1 and "600 lines" in got[0], got)
got = run([{**ok, "evidence": "docs/missing.md:1-2"}])
check("a file the repo does not have is refused", len(got) == 1 and "not in the project's repo" in got[0], got)
check("a card that exists opens; one that does not is refused",
      run([{**ok, "evidence": "ONODE-16"}]) == [] and "not a card" in run([{**ok, "evidence": "ONODE-999"}])[0])
check("a commit that exists opens; one that does not is refused",
      run([{**ok, "evidence": "abc1234def"}]) == [] and "not a commit" in run([{**ok, "evidence": "fff0000"}])[0])
check("a URL that answers opens; one that does not is refused",
      run([{**ok, "evidence": "https://good.example/x"}]) == []
      and "does not answer" in run([{**ok, "evidence": "https://bad.example/x"}])[0])
got = run([{**ok, "evidence": "the gateway team"}])
check("prose is not a reference", len(got) == 1 and "not a reference that can be opened" in got[0], got)
got = run([{**ok, "evidence": ["ONODE-16", "ONODE-999"]}])
check("each item of a list is opened (one bad of two is named)", len(got) == 1 and "ONODE-999" in got[0], got)

print("\n== 4. the default reader opens the project repo through git ==")
tmp = tempfile.mkdtemp(prefix="olympus_blocked_by_")
try:
    def git(*a):
        subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                       check=True, capture_output=True)
    git("init", "-q")
    os.makedirs(os.path.join(tmp, "docs"))
    with open(os.path.join(tmp, "docs", "plan.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(f"line {i}" for i in range(1, 11)) + "\n")
    git("add", "-A")
    git("commit", "-q", "-m", "plan")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    import core.contract_store as cs
    orig = cs.writer_workspace
    cs.writer_workspace = lambda key: tmp
    try:
        read = bb._git_reader("ZZB-1")
        check("a file on origin/main is read", (read("docs/plan.md") or "").startswith("line 1"))
        check("…a file that is not there is None", read("docs/nope.md") is None)
        got = bb.problems({"ticket": "ZZB-1", "blocked_by": [{"reason": "r", "evidence": "docs/plan.md:3-12"}]},
                          card_exists=lambda k: True, commit_exists=lambda s: True, url_ok=lambda u: True)
        check("…and its line count decides the range", len(got) == 1 and "10 lines" in got[0], got)
        sha = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        check("a real commit opens through git cat-file", bb._commit_checker("ZZB-1")(sha[:10]))
        check("…a made-up one does not", not bb._commit_checker("ZZB-1")("0123456789abcdef"))
    finally:
        cs.writer_workspace = orig
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 5. wiring ==")
p = open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read()
check("Prometheus's save runs it under the project's policy",
      '_policy_gate("contract.blocked_by_evidence", _blocked_problems' in p)
t = open(os.path.join(ROOT, "agents", "themis", "agent.py"), encoding="utf-8").read()
check("Themis gate 1 re-opens it before any verdict", "gaps += _blocked_problems(contract)" in t)
sk = open(os.path.join(ROOT, "agents", "prometheus", "skills", "10-role-and-contract.md"), encoding="utf-8").read()
check("Prometheus is told the field and what evidence opens", "`blocked_by`" in sk and "plan.md:586-590" in sk)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
