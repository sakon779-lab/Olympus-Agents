# -*- coding: utf-8 -*-
"""A card that says it is waiting on something must point at it — and the pointer must open (OLY-47, 13 Nov 2026).

MVPIT-85 said "blocked on the payment gateway"; Claude told the user it waited on a merchant
account; the real blocker was a business decision (company vs individual) at plan.md:586-590, one
level above. A sentence like that is never WRONG — "waiting" is always true — so no check of the
sentence can catch it (a word list is dodged, an LLM judge has to guess which sentence is the
claim). The check moves to a FIELD:

    "blocked_by": [{"reason": "decide company vs individual first", "evidence": "plan.md:586-590"}]

and every evidence item is OPENED, no LLM:
  * `path`, `path:12`, `path:12-30`  → the file is in the card's project repo (origin/main, else the
                                        card's branch) and the lines exist
  * `PROJ-123`                        → the card exists (the KB, else Jira)
  * a commit sha (7-40 hex)           → `git cat-file -e` in the project repo
  * `https://…`                       → it answers below 400
Missing evidence = not known; evidence that does not open = made up. Only a contract that DECLARES
`blocked_by` is checked — an ordinary card is never asked for evidence it does not have — and
acceptance criteria / out-of-scope are requirements, not claims, so they never need it.
Readers are injectable so evals run without git, Jira or the network.
"""
from __future__ import annotations

import re

_URL = re.compile(r"^https?://\S+$")
_CARD = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_FILE = re.compile(r"^(?P<path>[^\s:#]+?)(?:(?::|#L)(?P<a>\d+)(?:-L?(?P<b>\d+))?)?$")


def _items(blocked) -> list:
    if blocked in (None, "", [], {}):
        return []
    return blocked if isinstance(blocked, list) else [blocked]


def _evidence(item) -> list:
    ev = item.get("evidence") if isinstance(item, dict) else None
    if isinstance(ev, str):
        ev = [ev]
    return [str(e).strip() for e in (ev or []) if str(e).strip()]


def check_reference(ref: str, read_file, card_exists, commit_exists, url_ok) -> str:
    """'' when `ref` opens, else why not."""
    if _URL.match(ref):
        return "" if url_ok(ref) else f"{ref} does not answer (404, refused or unreachable)"
    if _CARD.match(ref):
        return "" if card_exists(ref) else f"{ref} is not a card that exists"
    if _SHA.match(ref):
        return "" if commit_exists(ref) else f"{ref} is not a commit in the project's repo"
    m = _FILE.match(ref)
    if m and ("/" in m["path"] or "." in m["path"]):
        text = read_file(m["path"])
        if text is None:
            return f"{m['path']} is not in the project's repo (origin/main or the card's branch)"
        if m["a"]:
            a, b = int(m["a"]), int(m["b"] or m["a"])
            n = len(text.splitlines())
            if a < 1 or b < a or b > n:
                return f"{ref}: lines {a}-{b} are not in {m['path']} ({n} lines)"
        return ""
    return (f"'{ref}' is not a reference that can be opened — give a file[:lines] in the project's "
            f"repo, a card key, a commit or a URL")


def problems(contract: dict, read_file=None, card_exists=None, commit_exists=None, url_ok=None) -> list:
    """Every way the contract's `blocked_by` fails to point at something real. [] when it declares none."""
    if not isinstance(contract, dict) or "blocked_by" not in contract:
        return []
    items = _items(contract.get("blocked_by"))
    if not items:
        return []
    key = str(contract.get("ticket") or "")
    read_file = read_file or _git_reader(key)
    card_exists = card_exists or _card_exists
    commit_exists = commit_exists or _commit_checker(key)
    url_ok = url_ok or _url_ok
    out = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            out.append(f"blocked_by[{i}] must be {{\"reason\": …, \"evidence\": …}}, got {str(item)[:60]!r}")
            continue
        if not str(item.get("reason") or "").strip():
            out.append(f"blocked_by[{i}] has no `reason` — say what the card waits for")
        refs = _evidence(item)
        if not refs:
            out.append(f"blocked_by[{i}] ('{str(item.get('reason') or '')[:60]}') has no `evidence` — point at "
                       f"where the blocker is written: a file:lines, a card, a commit or a URL. Without it the "
                       f"next reader guesses (MVPIT-85)")
            continue
        for ref in refs:
            why = check_reference(ref, read_file, card_exists, commit_exists, url_ok)
            if why:
                out.append(f"blocked_by[{i}] evidence: {why}")
    return out


# ── default readers (the real world) ────────────────────────────────────────

def _git_reader(key: str):
    def read(path: str):
        """The file's text at origin/main, else on the card's branch; None when neither has it."""
        import subprocess
        try:
            from core.contract_store import design_branch, writer_workspace
            ws = writer_workspace(key)
        except Exception:  # noqa: BLE001 — cannot look = not shown to exist
            return None
        rel = path.replace("\\", "/").lstrip("/")
        for ref in ["origin/main"] + ([f"origin/{design_branch(key)}"] if key else []):
            r = subprocess.run(["git", "-C", ws, "show", f"{ref}:{rel}"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
            if r.returncode == 0:
                return r.stdout
        return None
    return read


def _commit_checker(key: str):
    def exists(sha: str) -> bool:
        # an argument list, never a shell string: cmd.exe reads `^` as its escape character and
        # `<sha>^{commit}` reached git as `<sha>{commit}` (found by evals/test_blocked_by.py)
        import subprocess
        try:
            from core.contract_store import writer_workspace
            r = subprocess.run(["git", "-C", writer_workspace(key), "cat-file", "-e", f"{sha}^{{commit}}"],
                               capture_output=True)
            return r.returncode == 0
        except Exception:  # noqa: BLE001
            return False
    return exists


def _card_exists(card: str) -> bool:
    try:
        from core.tools.neo4j_ops import get_neo4j_driver
        with get_neo4j_driver() as d, d.session() as s:
            if s.run("MATCH (t:Ticket {id: $k}) WHERE t.summary IS NOT NULL RETURN 1 LIMIT 1", k=card).single():
                return True
    except Exception:  # noqa: BLE001
        pass
    from core.commit_links import _jira_current_key
    return _jira_current_key(card) is not None


def _url_ok(url: str) -> bool:
    try:
        import core.network_fix  # noqa: F401
        import requests
        r = requests.get(url, timeout=15, allow_redirects=True, stream=True)
        r.close()
        return r.status_code < 400
    except Exception:  # noqa: BLE001
        return False
