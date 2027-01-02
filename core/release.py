"""A project whose merge IS its release is tested before the merge (OLY-73, 2 Jan 2027).

The chain's order is gate 3 → merge → deploy QA → tests → red team. That is right for ONODE,
whose main reaches only the QA stack. DecoLens is different: Vercel deploys main on every push,
so a merge is the live site — and DECO-86's code reached decolens.app three times before QA
finished (one of them without the home page's links to /brand and /guide; reverted by hand).

A repo says so in `.olympus/project.json`: `"deploy": {"merge_is_release": true}`. Then gate 3's
APPROVE does not merge: the PR's head commit becomes the CANDIDATE, Hermes deploys exactly that
commit to the QA stack, Artemis tests it there, the red team attacks it when the project's policy
runs one per card, and only then gate 3 merges — and only that commit. If origin/main moved while
the candidate was being tested, or the PR's head is no longer the tested commit, the branch is
brought up to date and tested again; nothing untested is merged.

This module holds the declaration and the candidate record (logs/chain/candidates.json, so a
chain resumed in another process still knows what was tested). The choreography does the moving.
"""
from __future__ import annotations

import json
import os
import time
from typing import Optional

MAX_RETESTS = int(os.getenv("RELEASE_MAX_RETESTS", "2"))


def merge_is_release(issue_key: str) -> bool:
    """The card's project declares that a merge to main is its release. Unreadable = False: the
    old order is the one every project already runs, and a manifest that cannot be read fails
    louder elsewhere (Hermes refuses to deploy from it)."""
    try:
        from core.roles import declared_project
        proj = declared_project(issue_key) or {}
    except Exception:  # noqa: BLE001
        return False
    dep = proj.get("deploy") if isinstance(proj.get("deploy"), dict) else {}
    return dep.get("merge_is_release") is True


def _path() -> str:
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "candidates.json")


def _load() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(_path()) or ".", exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _path())


def record(issue_key: str, branch: str, sha: str, main_sha: str, retest: int = 0) -> dict:
    """The commit that is about to be deployed to QA and tested, and the main it was built on."""
    data = _load()
    rec = {"branch": branch, "sha": sha, "main_sha": main_sha, "retest": int(retest),
           "since": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    data[issue_key] = rec
    _save(data)
    return rec


def pending(issue_key: str) -> Optional[dict]:
    """The card's candidate waiting for its QA verdict, or None."""
    rec = _load().get(issue_key)
    return rec if isinstance(rec, dict) and rec.get("sha") else None


def clear(issue_key: str) -> None:
    data = _load()
    if data.pop(issue_key, None) is not None:
        _save(data)


def why_not_mergeable(rec: dict, main_now: str, pr_head: str) -> str:
    """'' when the tested commit is still what the merge would ship, else why not."""
    if not rec:
        return "no candidate on record"
    if pr_head and pr_head != rec.get("sha"):
        return f"the PR's head is {pr_head[:9]}, not the tested {str(rec.get('sha'))[:9]}"
    if main_now and main_now != rec.get("main_sha"):
        return (f"origin/main moved to {main_now[:9]} while {str(rec.get('sha'))[:9]} was tested "
                f"on {str(rec.get('main_sha'))[:9]}")
    return ""
