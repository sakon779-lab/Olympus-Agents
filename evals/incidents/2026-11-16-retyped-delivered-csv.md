---
date: 2026-11-16
title: A revision round re-typed the delivered test design, and learned it was not allowed to one refusal at a time
cards: [ONODE-12, ONODE-23, ONODE-29, ONODE-46, ONODE-53, OLY-47]
replay: evals/test_amend_one_report.py
guardrails:
  - tool.amend_scope
---

# What happened

"This save rewrites test cases that were already DELIVERED" was the third costliest rule on ONODE
in the record of what rounds cost: 52 tries. All 32 Athena rounds that met it were read, save by
save (counted from logs/history: 18 ended with the file saved, 9 handed it back, 5 were
cut off by the step or token cap).

- **23 of 32 re-typed the delivered file.** The refusal listed five or more delivered rows as
  CHANGED — 14, 16, 21 of them. Nothing in the round's first message said the card's CSV was already on origin/main;
  the first she heard of it was the refusal.
- **Validation came first, scope second — in 27 of 32.** The scope check ran only once validation
  had passed. So she fixed the validation errors of rows she was never allowed to touch — ONODE-12: four
  refusals, ONODE-23: six — and then was told to put every one of them back.
- **"Reproduce those rows EXACTLY" is how rows drift.** In 7 rounds the scope refusal came back
  straight after itself, two and three times (ONODE-12: TC-015/TC-016; ONODE-23: TC-001..003, then TC-001/002),
  each for a row re-typed slightly differently. A save has kept unsent delivered rows verbatim
  since 7 Nov; the refusal never said so.
- **The 9 rounds that handed it back ended the way the rule intends**: BLOCKED naming the rows the
  contract must declare, or "already delivered". Those are the rule working, not a cost of its
  wording. The record counts them as "still refused" all the same.

# What changed

- **Told up front** (`_delivered_brief`, first user message): the card's CSV is on origin/main
  with N rows; do not retype it; send only rows you add or change; which rows the contract (or a
  QA dispute) lets this round change, or that it may only add; how a delivered row leaves; an
  undeclared row that must change is a contract gap. `origin/main` is fetched first (refs only) —
  the round that most needs this is the one right after its PR merged.
- **One report**: a save with validation errors is judged for scope in the same pass. The rows it
  changed or removed out of scope go back as delivered in the draft (`_restored_draft`), validation
  is re-judged on what is left, and the refusal carries both. If nothing else is wrong, the scope
  refusal alone.
- **The advice is what a save can do**: leave those rows out; send just the rows you add or may
  change (one is enough to save the draft); or end the round — "nothing to deliver" when there is
  nothing to add, or naming the rows the contract must declare.
- **"Nothing to deliver" on evidence** (`_delivered_stands`): a round told up front may end with no
  PR and no refused save only when the delivered CSV cites every acceptance id of the contract;
  otherwise the missing ids are named and the round goes on.

# How it is replayed

`evals/test_amend_one_report.py`: the brief; a whole file retyped with one broken row of her own →
one refusal, the draft restored; one fixed row saves the file with the delivered rows verbatim; the
scope-only refusal and its draft; the nothing-to-deliver check in both directions.

# What it did not settle

No live round has run since. The 📦 paragraph costs a `git fetch` at the start of every Athena
round on a card with a clone. Whether rounds now open with a partial save is what the next ONODE
revision will show: `python -m core.worked --costly ONODE --days 7`.
