"""How often did delivered cards write outside their contract's files_to_touch? (OLY-69, step 1)

No LLM, read only. Every commit the DEVELOPER (author Hephaestus) made on the project's origin/main
is judged against the card's contract as it stood on the branch at that commit, by core.write_scope: named in files_to_touch, a test, the card's contract, its changeset, a lockfile —
or OUTSIDE. The answer decides whether completion.writes_within_contract starts as enforce or advisory.

    python -m tools.audit_write_scope ONODE [--repo D:/WorkSpace/olympus-node-demo_Apollo] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from typing import Dict, List

from core import write_scope
from core.commit_links import subject_keys


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def developer_commits(repo: str, author: str = "Hephaestus", base: str = "origin/main") -> List[dict]:
    """The developer's own commits on `base` (no merges), oldest first, each with the ONE card its
    subject declares and the files it changed. A person's commit that mentions a card, and the
    designer's / UI designer's commits on the shared branch, are not his writes."""
    out, cur = [], None
    for line in _git(repo, "log", base, "--no-merges", "--reverse", f"--author=^{author} <",
                     "--format=@@%H\t%s", "--name-only").splitlines():
        if line.startswith("@@"):
            sha, _, subject = line[2:].partition("\t")
            keys = subject_keys(subject)
            cur = {"sha": sha, "key": keys[0].upper() if len(keys) == 1 else None, "files": []}
            out.append(cur)
        elif line.strip() and cur is not None:
            cur["files"].append(line.strip())
    return [c for c in out if c["key"]]


def _contract_at(repo: str, sha: str, key: str):
    """The card's contract as it stood on the branch at that commit (a revision's files_to_touch
    names only what the revision changes; judging round 1 by round 3's list is wrong)."""
    try:
        return json.loads(_git(repo, "show", f"{sha}:.olympus/contracts/{key}.json"))
    except (ValueError, subprocess.CalledProcessError):
        return None


def _net_changed(repo: str, first: str, last: str, path: str) -> bool:
    """Did the card's commits change the file in the end? (a change reverted later is not a write)"""
    r = subprocess.run(["git", "-C", repo, "diff", "--quiet", f"{first}^", last, "--", path],
                       capture_output=True)
    return r.returncode != 0


def _is_test_any():
    """A file any of the project's stacks calls a test (a monorepo holds node-ts and react-native)."""
    from core.toolchain import load
    chains = [load("Hephaestus", s) for s in ("node-ts", "react-native", "python-fastapi")]
    return lambda p: any(tc.classify(p) == "test" for tc in chains)


def audit(repo: str, base: str = "origin/main") -> dict:
    manifest = {}
    try:
        manifest = json.loads(_git(repo, "show", f"{base}:.olympus/project.json"))
    except (ValueError, subprocess.CalledProcessError):
        pass
    from core import migrations
    cfg = migrations.normalise(manifest.get("migrations"))
    changelog = migrations.changelog_dir(cfg) if cfg else None
    is_test = _is_test_any()
    apps = {n: (a or {}).get("root", ".") for n, a in (manifest.get("apps") or {}).items()}
    by_card: Dict[str, List[dict]] = defaultdict(list)
    for c in developer_commits(repo, base=base):
        by_card[c["key"]].append(c)
    rows, reasons, outside_files = [], Counter(), Counter()
    no_contract = []
    for key in sorted(by_card, key=lambda k: int(k.rsplit("-", 1)[1]) if k.rsplit("-", 1)[1].isdigit() else 0):
        commits = by_card[key]
        first, last = commits[0]["sha"], commits[-1]["sha"]
        judged: Dict[str, str] = {}
        for c in commits:
            contract = _contract_at(repo, c["sha"], key)
            if contract is None:
                no_contract.append(f"{key}@{c['sha'][:7]}")
            b = write_scope.breakdown(c["files"], key, contract, is_test, changelog, apps)
            for r, fs in b.items():
                for f in fs:
                    # a file allowed by any round's contract is allowed
                    if judged.get(f) in (None, "outside"):
                        judged[f] = r
        changed = [f for f in judged if _net_changed(repo, first, last, f)]
        for f in changed:
            reasons[judged[f]] += 1
        out = sorted(f for f in changed if judged[f] == "outside")
        outside_files.update(out)
        rows.append({"key": key, "changed": len(changed), "outside": out, "commits": len(commits)})
    return {"repo": repo, "cards": len(rows), "cards_outside": sum(1 for r in rows if r["outside"]),
            "files_by_reason": dict(reasons), "rows": rows, "outside_files": outside_files.most_common(),
            "no_contract": no_contract}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--repo", help="a clone of the project's repo (default: Apollo's clone)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    repo = a.repo
    if not repo:
        from core.config import settings
        url = getattr(settings, f"DEV_REPO_URL_{a.project.upper()}", None) or os.getenv(f"DEV_REPO_URL_{a.project.upper()}", "")
        name = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        repo = os.path.join(os.path.dirname(settings.AGENT_WORKSPACE.rstrip("/\\")) or "D:/WorkSpace", f"{name}_Apollo")
    r = audit(repo)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    print(f"{r['repo']}: {r['cards']} cards the developer committed to; {r['cards_outside']} wrote outside files_to_touch")
    if r["no_contract"]:
        print(f"commits with no contract on the branch (judged as naming nothing): {len(r['no_contract'])}")
    print("files by reason:", r["files_by_reason"])
    for row in r["rows"]:
        if row["outside"]:
            print(f"  {row['key']}: {len(row['outside'])}/{row['changed']} outside — " + ", ".join(row["outside"][:8]))
    print("most common outside files:", r["outside_files"][:15])
    return 0


if __name__ == "__main__":
    sys.exit(main())
