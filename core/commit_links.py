# -*- coding: utf-8 -*-
"""Code → card links from git history: the card whose commits WROTE the code (OLY-?, 12 Nov 2026).

A third source for IMPLEMENTS, between `exact` (the card names the code) and `semantic` (an LLM
picked it from vector candidates): `commit` — `git blame` on the code as it stands, and each line
credited to the card its commit's SUBJECT names. Evidence, not a guess: the agents write
`Design(ONODE-53): …` / `ONODE-53: …` on every commit (193 of 193 on ONODE's main), and Olympus's
own commits carry `(SCRUM-64)` — keys that moved to OLY on 11 Nov, resolved through Jira, which
answers an old key with the new one.

Rules (each one a mistake it prevents):
  * the subject alone decides, and a declared key wins: `Type(KEY): …`, `KEY: …` or a trailing
    `(KEY)`; only without one does every key in the subject count. "break the loop that killed two
    SCRUM-37 rounds (SCRUM-64)" is SCRUM-64's work, not SCRUM-37's
  * a merge commit credits nobody (its lines were written on the branch, by the card's commits)
  * a commit touching more than MAX_COMMIT_FILES files credits nobody (a bulk move or reformat:
    `Chore(olympus): design contract ของ PLRS ย้ายเข้า repo` carried 46 files)
  * a card is credited with a node when it wrote MIN_LINES of its lines or MIN_SHARE of them —
    a two-line touch-up of someone else's 40-line function is not "implementing" it
  * only cards of the code's epic (HAS_PARENT*1..2, no Subtask); a key that is not one, after
    Jira resolution, is dropped
  * `module` and `imports` nodes are skipped (a file header / import block is everybody's)
`git blame -w -M`: whitespace changes and lines moved within a file keep their author. Not -C: a
function COPIED into another file is the copying card's work (FakeRepo in ONODE-32's test was
credited to ONODE-10, whose test it was copied from).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter

MAX_COMMIT_FILES = 50
MIN_LINES = 3
MIN_SHARE = 0.25
SKIP_TYPES = ("module", "imports")

_KEY = r"[A-Z][A-Z0-9]*-\d+"
_LEAD = re.compile(rf"^[A-Za-z]*\(({_KEY})\)|^({_KEY})\b")
_TRAIL = re.compile(rf"\(({_KEY}(?:\s*[,/&+]\s*{_KEY})*)\)\s*\.?\s*$")
_ANY = re.compile(rf"(?<![A-Za-z0-9_-]){_KEY}(?![A-Za-z0-9_])")
_ZERO = "0" * 40
_DIRS: dict = {}
_REPOS: dict = {}

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "jira_key_moves.json")


def subject_keys(subject: str) -> list:
    """The card keys a commit subject declares. [] for a merge."""
    s = (subject or "").strip()
    if not s or s.lower().startswith("merge "):
        return []
    m = _LEAD.match(s)
    if m:
        return [m.group(1) or m.group(2)]
    m = _TRAIL.search(s)
    if m:
        return re.findall(_KEY, m.group(1))
    return list(dict.fromkeys(_ANY.findall(s)))


def _git(repo: str, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class Repo:
    """One git checkout: blame per file, file count per commit (both cached)."""

    def __init__(self, root: str):
        self.root = root
        self._files: dict = {}

    @staticmethod
    def of(path: str) -> "Repo | None":
        """The checkout holding `path` (one Repo per checkout, so its caches are shared)."""
        d = os.path.dirname(os.path.abspath(path))
        if d not in _DIRS:
            r = _git(d, "rev-parse", "--show-toplevel")
            top = r.stdout.strip() if r.returncode == 0 else ""
            _DIRS[d] = _REPOS.setdefault(os.path.normcase(os.path.abspath(top)), Repo(top)) if top else None
        return _DIRS[d]

    def rel(self, path: str) -> str:
        return os.path.relpath(os.path.abspath(path), os.path.abspath(self.root)).replace("\\", "/")

    def blame(self, path: str) -> tuple:
        """(sha per line — index 0 = line 1, {sha: subject}). ([], {}) when git cannot blame it."""
        r = _git(self.root, "blame", "-w", "-M", "--line-porcelain", "--", self.rel(path))
        if r.returncode != 0:
            return [], {}
        shas, subjects, cur = [], {}, None
        for line in r.stdout.splitlines():
            if line.startswith("\t"):
                shas.append(cur)
                continue
            head = line.split(" ", 1)[0]
            if len(head) == 40 and re.fullmatch(r"[0-9a-f]{40}", head):
                cur = head
            elif line.startswith("summary ") and cur:
                subjects[cur] = line[8:]
        return shas, subjects

    def files_in(self, sha: str) -> int:
        if sha not in self._files:
            r = _git(self.root, "show", "--format=", "--name-only", sha)
            self._files[sha] = len([x for x in r.stdout.splitlines() if x.strip()]) if r.returncode == 0 else 0
        return self._files[sha]


class KeyResolver:
    """A commit's key → a card of the epic, or None. Keys the epic does not hold are asked of Jira
    once (a moved card answers with its new key) and remembered in logs/jira_key_moves.json."""

    def __init__(self, cards: set, jira_lookup=None, cache_path: str = CACHE_PATH):
        self.cards = set(cards)
        self.cache_path = cache_path
        self.lookup = jira_lookup or _jira_current_key
        try:
            with open(cache_path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}
        self.dirty = False

    def __call__(self, key: str):
        if key in self.cards:
            return key
        if key not in self.cache:
            self.cache[key] = self.lookup(key)
            self.dirty = True
        new = self.cache[key]
        return new if new in self.cards else None

    def save(self) -> None:
        if not self.dirty:
            return
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, indent=1, sort_keys=True)
        except OSError:
            pass


def _jira_current_key(key: str):
    """The key Jira files this issue under now (a moved card answers with its new key); None when
    Jira does not know it or cannot be asked."""
    try:
        import core.network_fix  # noqa: F401
        from core.config import settings
        from core.tools.jira_ops import _jira_api
        st, j = _jira_api("GET", f"{settings.JIRA_URL.rstrip('/')}/rest/api/3/issue/{key}?fields=summary")
        return j.get("key") if st == 200 and isinstance(j, dict) else None
    except Exception:  # noqa: BLE001 — unknown is not a card
        return None


def cards_for_nodes(nodes: list, resolve, repo_of=Repo.of) -> dict:
    """{node_id: {card: lines}} for nodes carrying file_path, lineno, end_lineno, type.
    Also returns stats under the key None: {"files", "skipped_bulk", "unresolved"}."""
    out, stats = {}, Counter()
    unresolved = Counter()
    by_file = {}
    for n in nodes:
        if n.get("type") in SKIP_TYPES or not n.get("lineno") or not n.get("file_path"):
            continue
        by_file.setdefault(n["file_path"], []).append(n)
    for path, ns in by_file.items():
        repo = repo_of(path) if os.path.exists(path) else None
        if repo is None:
            continue
        shas, subjects = repo.blame(path)
        if not shas:
            continue
        stats["files"] += 1
        line_card = []
        card_of_sha = {}
        for sha in shas:
            if sha not in card_of_sha:
                cards = []
                if sha and sha != _ZERO:
                    keys = subject_keys(subjects.get(sha, ""))
                    if keys and repo.files_in(sha) > MAX_COMMIT_FILES:
                        stats["skipped_bulk"] += 1
                        keys = []
                    for k in keys:
                        c = resolve(k)
                        if c:
                            cards.append(c)
                        else:
                            unresolved[k] += 1
                card_of_sha[sha] = cards
            line_card.append(card_of_sha[sha])
        for n in ns:
            lo, hi = int(n["lineno"]), int(n.get("end_lineno") or n["lineno"])
            span = line_card[max(lo - 1, 0):hi]
            if not span:
                continue
            count = Counter(c for cards in span for c in cards)
            keep = {c: k for c, k in count.items() if k >= MIN_LINES or k / len(span) >= MIN_SHARE}
            if keep:
                out[n["node_id"]] = keep
    out[None] = {"files": stats["files"], "skipped_bulk": stats["skipped_bulk"],
                 "unresolved": dict(unresolved.most_common(10))}
    return out


def epic_cards(session, epic_key: str) -> set:
    return {r["id"] for r in session.run(
        "MATCH (t:Ticket)-[:HAS_PARENT*1..2]->(:Ticket {id: $e}) WHERE coalesce(t.type, '') <> 'Subtask' "
        "RETURN t.id AS id", e=epic_key)}


def epic_nodes(session, epic_key: str, specific_file: str = None) -> list:
    rows = session.run(
        "MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id: $e}) WHERE c.lineno IS NOT NULL "
        "RETURN c.node_id AS node_id, c.file_path AS file_path, c.lineno AS lineno, "
        "c.end_lineno AS end_lineno, c.type AS type", e=epic_key).data()
    if specific_file:
        want = os.path.normcase(os.path.abspath(specific_file))
        rows = [r for r in rows if os.path.normcase(os.path.abspath(r["file_path"] or "")) == want]
    return rows


def write_links(session, links: dict) -> int:
    """MERGE the commit links; an exact edge stays exact, a semantic one becomes commit."""
    rows = [[nid, card] for nid, cards in links.items() if nid is not None for card in cards]
    for i in range(0, len(rows), 500):
        session.run("UNWIND $rows AS r MATCH (c:CodeNode {node_id: r[0]}) MATCH (t:Ticket {id: r[1]}) "
                    "MERGE (c)-[e:IMPLEMENTS]->(t) "
                    "SET e.source = CASE WHEN e.source = 'exact' THEN 'exact' ELSE 'commit' END",
                    rows=rows[i:i + 500])
    return len(rows)


def superseded_guesses(session, node_ids: list) -> list:
    """[(node, ticket)] semantic edges on nodes that now carry evidence (exact or commit): the AI
    mapper only ever filled nodes with no link — evidence makes its guess redundant."""
    return [(r["n"], r["t"]) for r in session.run(
        "UNWIND $ids AS nid MATCH (c:CodeNode {node_id: nid})-[e:IMPLEMENTS]->(t:Ticket) "
        "WHERE coalesce(e.source, 'semantic') = 'semantic' "
        "AND EXISTS { MATCH (c)-[x:IMPLEMENTS]->(:Ticket) WHERE x.source IN ['exact', 'commit'] } "
        "RETURN c.node_id AS n, t.id AS t", ids=node_ids)]


def delete_edges(session, rows: list) -> int:
    n = 0
    for i in range(0, len(rows), 500):
        n += session.run("UNWIND $rows AS r MATCH (:CodeNode {node_id: r[0]})-[e:IMPLEMENTS]->(:Ticket {id: r[1]}) "
                         "DELETE e RETURN count(*) AS n", rows=[list(x) for x in rows[i:i + 500]]).single()["n"]
    return n


def run_commit_pass(session, epic_key: str, specific_file: str = None) -> int:
    """The pipeline's pass: link the epic's code (or one file's) to the cards whose commits wrote
    it, then drop AI guesses the evidence supersedes. Returns links written; never raises."""
    try:
        resolve = KeyResolver(epic_cards(session, epic_key))
        links = cards_for_nodes(epic_nodes(session, epic_key, specific_file), resolve)
        resolve.save()
        links.pop(None, None)
        n = write_links(session, links)
        stale = superseded_guesses(session, list(links))
        if stale:
            delete_edges(session, stale)
        return n
    except Exception as e:  # noqa: BLE001 — enrichment must never sink a sync
        import logging
        logging.getLogger(__name__).warning(f"commit pass skipped for {epic_key}: {e}")
        return 0
