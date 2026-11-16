---
date: 2026-11-16
title: ONODE-60's test design was refused eight times by two gates that were both wrong
cards: [ONODE-60]
replay: evals/test_db_rule_rows.py
guardrails:
  - artifact.test_rows
---

# What happened

ONODE-60 is the fix card for SEC-ONODE-29-3 (a gateway txn_id that differs only by trailing
whitespace buys a second pass). Prometheus's contract passed gate 1 on its third save. Athena's
round ended four minutes later: "8 save_test_design rejections in a row — the round is
determined". The last five refusals were the same two lines, and both were the gate's mistake.

1. `[TC-005] ExpectedResult expects the constraint 'passes_txn_id_unique' to refuse the write, but
   the contract's schema_changes declare no constraint`. The card keeps ONODE-23's UNIQUE index as
   its last line of defence (B6) and changes no schema itself. The index is on the deployed
   database because ONODE-23 was delivered; the gate read only THIS card's `schema_changes`.
2. `1 error_contract case(s) have NO test case at all: HTTP 409 'txn_id already used for a different
   purchase'`. Her TC-003 was that case: first purchase 201, second purchase 409, as a two-answer
   expectation — the form ONODE-29's delivered rows use. The coverage check read the cell whole:
   the first status with the only detail, `(201, 'txn_id already used…')`. "Add one row per missing
   case" could only be answered with the row she had already sent.

The loop's own last line had it right: "When the error count does not move, suspect the harness,
not the rows."

# What changed

- `_validate_constraint_rows`: a name missing from the card's own `schema_changes` is looked up in
  the project's delivered contracts (`_delivered_constraints`, origin/main); the refusal lists both.
  The project not being readable leaves the card's own declaration to decide.
- `_validate_error_coverage`: each ` | ` step of an expectation is read as its own answer.

# How it is replayed

`evals/test_db_rule_rows.py` (a delivered card's constraint; an invented name still refused) and
`evals/test_athena_covers.py` (the two-answer row in list and in ` | ` form; the right text under
the wrong status covers nothing). Her 22 rows as the draft stood at the eighth refusal, judged
again: the constraint gate is clear and the 409 is covered.

# What it did not settle

A second-list drift of the usual kind: one fact (what the deployed schema holds) lived in every
delivered contract, and this gate asked one of them. Other gates that read "the contract's"
schema or endpoints for a fact the whole project owns were not audited.
