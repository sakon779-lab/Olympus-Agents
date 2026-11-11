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


def require_card_key(key, what: str = "ticket") -> str:
    """The key, or ValueError naming what would have been written under it."""
    k = str(key or "").strip()
    if not CARD_KEY.match(k):
        raise ValueError(f"'{key}' is not an issue key (PROJ-123) — refusing to write {what} under a "
                         f"Ticket no Jira card matches")
    return k
