---
date: 2026-11-16
title: ONODE-60 declared another card's row, nobody amended it, and main went red on it
cards: [ONODE-60, ONODE-12]
replay: evals/test_cross_card_amend.py
guardrails:
  - review.amend_scope
  - tool.amend_scope
  - completion.tests_must_pass
---

# What happened

ONODE-60 trims the gateway's txn_id before it is stored. ONODE-12's delivered TC-004 says the
opposite ("stored and echoed EXACTLY as received"). After the merge and deploy Artemis reported
`RED ELSEWHERE: ONODE-12: TC-004`, and the automatic cross-card revision did its part: Prometheus
declared `modifies.cards: {ONODE-12: [TC-004]}`. Then three things in a row let it through.

1. **Athena did not amend the row.** Her first message named it as this round's work — and, two
   paragraphs later, carried the delivered-file paragraph added that same morning (`e9b2e55`):
   "Nothing lets this round change a delivered row … you may only ADD rows … a save that changes it
   is refused." It was written about her own card's file and worded for every delivered row. She
   did not try the save: "the save gate refuses a change to a delivered row".
2. **Gate 2 logged it and passed.** `ONODE-12: TC-004 is declared in modifies.cards and unchanged
   vs origin/main (already delivered, or a stale declaration) — not a gap`. The tolerance exists
   for an amendment merged in an earlier round (ONODE-29 r15); nothing told the two cases apart.
3. **Artemis reported the red as an app defect.** ONODE-12's test said what its unamended row
   said, so he left it and called `report_app_defect("TC-004", …)` — accepted, because ONODE-60 has
   a TC-004 of its own. The chain sent the developer "ONODE-60 TC-004: the app trims the txn_id".
   Hephaestus answered that this is the contract's own B2, changed nothing, and the Definition of
   Done refused his task_complete three times. The chain stopped with QA main red on one test.

# What changed

- Athena's delivered-file paragraph speaks of THIS file by name, and when the contract declares
  `modifies.cards` it lists those rows as this round's work, each in its own file.
- Gate 2 (`_validate_amend_scope`): a declared row unchanged on the branch is a gap unless a commit
  of the changing card has already touched that file on origin/main (`_amended_on_main`, read from
  `git log` subjects); git not answering leaves it advisory.
- The tests-must-pass hook remembers the red by card, and its note for a declared card's red says:
  a row still as delivered is disputed (`dispute_test_row`), never an app defect.
- `report_app_defect` refuses a case the last run does not show red for THIS card, and names the
  cards that are red.

# How it is replayed

`evals/test_cross_card_amend.py` §7 (a real git history for `_amended_on_main`; gate 2 on the three
answers; the hook and `report_app_defect` on ONODE-60's run) and `evals/test_amend_one_report.py` §1.

# What it did not settle

- A developer handed a "defect" that is the contract's own rule has no verb to say so; his round
  ends on three refusals of the Definition of Done. With the row disputed instead, the case should
  not reach him, but the dead end is still there.
- The paragraph that misled Athena was written to cure a different loop (re-typing delivered
  files). A first-message paragraph is read as a rule about everything it could be about.
