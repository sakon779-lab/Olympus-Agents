"""Which files a card's branch may change: the ones its contract names (OLY-69).

"Delegation Is the Attack Surface" (arXiv 2612.26127): instructions planted in repo and test files
landed in 24 of 24 runs when the agent was handed "make the tests pass", and in 0-6 when the task was
named. "Make Athena's tests pass" is how Hephaestus works every round. The fence (OLY-62) tells him a
file's text is not his operator; this is the check that does not depend on him believing it: a file
the branch changes must be one the contract's `files_to_touch` names.

Always allowed, whatever the contract says:
  - a test file (the stack's toolchain decides, `Toolchain.classify` == "test") — tests and fixtures
    are the developer's own work and the card never lists them all;
  - the card's own contract files, `.olympus/contracts/<KEY>.*`;
  - the card's generated changeset and the master changelog that includes it (`core.migrations`);
  - a lockfile next to a manifest the contract names (package.json → package-lock.json, …).

A `files_to_touch` entry is "<path> — what changes"; its path is the first token. An entry that ends
in "/" names a folder; one with * or ? is a glob. In a monorepo the designer often writes the APP's name
first ("api/src/routes/passes.ts" for the app "api" whose root is "."): `apps` maps that prefix to the
app's root.
"""
from __future__ import annotations

import fnmatch
import re
from typing import Callable, Dict, Iterable, List, Optional

LOCKFILES = {
    "package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"),
    "pyproject.toml": ("poetry.lock", "uv.lock", "pdm.lock"),
    "requirements.in": ("requirements.txt",),
    "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",),
    "Gemfile": ("Gemfile.lock",),
}

_SEP = re.compile(r"\s+(?:[—–-]{1,2}|:)\s+|\s*\(")


def _norm(path: str) -> str:
    p = str(path or "").strip().strip("`'\"").replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _app_root(path: str, apps: Optional[Dict[str, str]]) -> str:
    for name, root in (apps or {}).items():
        r = _norm(root or ".").rstrip("/")
        r = "" if r in ("", ".") else r + "/"
        if path.startswith(name + "/") and not path.startswith(r or "\0"):
            return r + path[len(name) + 1:]
    return path


def declared_paths(files_to_touch, apps: Optional[Dict[str, str]] = None) -> List[str]:
    """The paths a contract's files_to_touch names (the first token of each entry, normalised, an app
    name in front mapped to the app's root)."""
    out: List[str] = []
    for entry in files_to_touch or []:
        if isinstance(entry, dict):
            entry = entry.get("path") or entry.get("file") or ""
        text = str(entry or "").strip()
        if not text:
            continue
        head = _SEP.split(text, maxsplit=1)[0].strip()
        head = head.split()[0] if head.split() else ""
        head = _norm(head).rstrip(",;.")
        if head and ("/" in head or "." in head):
            out.append(_app_root(head, apps))
    return out


def _named(path: str, declared: Iterable[str]) -> bool:
    for d in declared:
        if path == d:
            return True
        if d.endswith("/") and path.startswith(d):
            return True
        if any(c in d for c in "*?[") and fnmatch.fnmatch(path, d):
            return True
    return False


def _lockfile_of_declared(path: str, declared: List[str]) -> bool:
    folder, _, name = path.rpartition("/")
    for manifest, locks in LOCKFILES.items():
        if name in locks and (f"{folder}/{manifest}" if folder else manifest) in declared:
            return True
    return False


def why_allowed(path: str, key: str, declared: List[str], is_test: Callable[[str], bool],
                changelog_dir: Optional[str] = None) -> Optional[str]:
    """The reason a changed file is in scope, or None (out of scope)."""
    p = _norm(path)
    k = (key or "").strip().upper()
    if _named(p, declared):
        return "named"
    if is_test(p):
        return "test"
    if k and re.fullmatch(rf"(?:.*/)?\.olympus/contracts/{re.escape(k)}(?:\.[A-Za-z]+)+", p):
        return "contract"
    if changelog_dir:
        d = changelog_dir.rstrip("/")
        if p == f"{d}/cards/{k}.sql" or (p.startswith(d + "/") and p.rsplit("/", 1)[-1].startswith("master.")):
            return "changeset"
    if _lockfile_of_declared(p, declared):
        return "lockfile"
    return None


def out_of_scope(changed: Iterable[str], key: str, contract: Optional[dict],
                 is_test: Callable[[str], bool], changelog_dir: Optional[str] = None,
                 apps: Optional[Dict[str, str]] = None) -> List[str]:
    """The changed files the contract does not cover, in order. A missing contract covers nothing."""
    declared = declared_paths((contract or {}).get("files_to_touch"), apps)
    return [p for p in (_norm(c) for c in changed if c)
            if p and why_allowed(p, key, declared, is_test, changelog_dir) is None]


def breakdown(changed: Iterable[str], key: str, contract: Optional[dict],
              is_test: Callable[[str], bool], changelog_dir: Optional[str] = None,
              apps: Optional[Dict[str, str]] = None) -> Dict[str, List[str]]:
    """Every changed file by the reason it is allowed; 'outside' = none."""
    declared = declared_paths((contract or {}).get("files_to_touch"), apps)
    out: Dict[str, List[str]] = {}
    for c in changed:
        p = _norm(c)
        if p:
            out.setdefault(why_allowed(p, key, declared, is_test, changelog_dir) or "outside", []).append(p)
    return out
