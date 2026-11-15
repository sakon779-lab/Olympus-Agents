# -*- coding: utf-8 -*-
"""What a card key is, for every writer that can CREATE a Ticket node (11 Nov 2026).

`MERGE (t:Ticket {id: $key})` creates the ticket when it is not there, so any writer handed a key
that is not a Jira issue grows the graph a ticket no Jira card matches — silently. Found on 11 Nov:
SCRUM-DEMO-1 (20 TestCases, written into the REAL graph by evals/run_athena_eval.py, whose
fixture CSV went through Athena's save → sync_test_pipeline), SCRUM-999 (7 CodeNodes of
dummy_payment.py, 6 of them claiming to implement the real SCRUM-30), SCRUM-97/99 (cards deleted
in Jira, their TestCases left behind). The shape is checked at write time here; a well-formed key
Jira does not know is caught by the KB coverage check (`placeholder Ticket`) and removed with
tools/prune_placeholder_tickets.
"""
import re

CARD_KEY = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")


def is_card_key(key) -> bool:
    return bool(CARD_KEY.match(str(key or "").strip()))


_JIRA_SEEN = {}


def jira_status(key: str) -> str:
    """'exists' | 'gone' | 'unknown' — Jira's own answer for a well-formed key, cached per process.
    'unknown' (no Jira configured, a network stumble, 401/5xx) never blocks a writer: only a 404 is
    proof that no card matches. Added 15 Nov 2026: SCRUM-97/99 — cards deleted in Jira — came back
    into the graph a fourth day after they were pruned, because evals/test_athena_unit.py sent its
    fixtures through Athena's real save → sync_test_pipeline, and the shape check alone let a
    well-formed key through."""
    k = str(key or "").strip().upper()
    if not CARD_KEY.match(k):
        return "gone"
    if k in _JIRA_SEEN:
        return _JIRA_SEEN[k]
    try:
        import core.network_fix  # noqa: F401
        from core.config import settings
        from core.tools.jira_ops import _jira_api
        if not settings.JIRA_URL:
            return "unknown"
        code, _ = _jira_api("GET", f"{settings.JIRA_URL.rstrip('/')}/rest/api/3/issue/{k}?fields=summary")
        st = "exists" if code == 200 else ("gone" if code == 404 else "unknown")
    except Exception:
        st = "unknown"
    if st != "unknown":
        _JIRA_SEEN[k] = st
    return st


def require_card_key(key, what: str = "ticket") -> str:
    """The key, or ValueError naming what would have been written under it."""
    k = str(key or "").strip()
    if not CARD_KEY.match(k):
        raise ValueError(f"'{key}' is not an issue key (PROJ-123) — refusing to write {what} under a "
                         f"Ticket no Jira card matches")
    return k
