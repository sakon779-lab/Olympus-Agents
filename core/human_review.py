"""Paths a person reviews BEFORE gate 3 merges (user, 26 Dec 2026, `review.human_paths`).

Gate 3 `auto` = AI merges, a person reviews after. That holds for code a later card can fix; it does
not hold for a database change that has already run on every environment by the time anyone reads
the PR. ONODE-95 merged a changeset that dropped a key and never added the one its contract named,
and its gate-3 replays caught it in 1 of 3 runs (`tools/ab_review_framing.py`); ONODE-102 merged two
foreign keys on one column — a row then has to be in BOTH parent tables — approved at gates 1 and 3,
and every normal cancellation on QA answered 500.

So a PR whose branch touches one of these paths is APPROVED by gate 3 and left for a person to
merge (comment + label `needs-human-review`), whatever the project's gate-3 mode. The list is:

- the project's own, `.olympus/project.json` `"review": {"human_paths": ["db/changelog/", …]}`
  (per app in a monorepo; an empty list = nothing held), else
- the folder of the project's declared migrations changelog (`migrations.changelog`) — a project
  that versions its database through a tool has said where its schema lives.

Policy id `review.human_paths`: enforce (default) = held; advisory = merged, the comment says it
should have been read first; off = nothing.
"""
from typing import List, Optional

LABEL = "needs-human-review"


def paths_for(issue_key: str, manifest: Optional[dict] = None) -> List[str]:
    """The path prefixes a person reviews before merge, for the card's project."""
    if manifest is None:
        try:
            from core.roles import declared_project
            manifest = declared_project(issue_key) or {}
        except Exception:  # noqa: BLE001
            manifest = {}
    review = manifest.get("review") if isinstance(manifest.get("review"), dict) else {}
    if "human_paths" in review:
        raw = review.get("human_paths") or []
        if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
            raise ValueError("review.human_paths must be a list of path prefixes")
        return [p.strip().lstrip("./") for p in raw if p.strip()]
    try:
        from core import migrations
        cfg = migrations.normalise(manifest.get("migrations"))
        if cfg:
            d = migrations.changelog_dir(cfg).strip().lstrip("./")
            if d:
                return [d.rstrip("/") + "/"]
    except Exception:  # noqa: BLE001
        pass
    return []


def held(files: List[str], prefixes: List[str]) -> List[str]:
    """The files of the branch that fall under a prefix (a prefix is a folder or a file path)."""
    out = []
    for f in files or []:
        f = f.strip().lstrip("./")
        for p in prefixes or []:
            if f == p.rstrip("/") or f.startswith(p if p.endswith("/") else p + "/") or f == p:
                out.append(f)
                break
    return out


def comment(key: str, files: List[str], summary: str) -> str:
    shown = "\n".join(f"- `{f}`" for f in files[:20]) + ("\n- …" if len(files) > 20 else "")
    return (f"**🤖 Olympus gate 3: APPROVE — left for a person to merge.** Label `{LABEL}`.\n\n"
            f"{summary or '(no summary)'}\n\n"
            f"This branch touches paths the project reviews BEFORE merge (`review.human_paths`):\n{shown}\n\n"
            f"A database change runs on every environment the moment the PR merges, so it is read first.\n"
            f"After merging, continue the chain: `python run_fullchain.py {key} code.merged`")
