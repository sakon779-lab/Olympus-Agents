---
date: 2026-11-16
title: ONODE-66's test designer was right nine times and could not end her round
cards: [ONODE-66]
replay: evals/test_amend_one_report.py
guardrails:
  - artifact.test_rows
  - completion.pr_required
---

# What happened

ONODE-66 makes a request that matches no route answer 404 `{"detail": "Not Found"}`; its B5 says a
404 a route produces itself (GET /passes/999999999 → "pass not found") stays as it is. The
delivered TC-006 expected the new body for that request; Artemis's run disputed it, correctly,
and the row went back to Athena. Her round used all 25 steps and delivered nothing:

- the corrected row — `HTTP 404 … {'detail': 'pass not found'}` — was refused: "NOT in the design
  contract's error_contract. Do NOT invent error messages". The message is ONODE-10's, delivered
  months of cards ago; the gate read only this card's list;
- retiring the row was refused: "Acceptance ids no row covers: [B5]";
- she then said `BLOCKED — contract gap: B5, W4 cannot be shown` — and task_complete answered
  "You have NOT created a Pull Request yet". Nine times. The chain reads a BLOCKED verdict only
  from a round that ends (`_blocked_on_contract`), and hers ended "Max steps reached".

Gate 2's reviewer had said it in its advisory when the CSV was first approved: "TC-006 expects
wrong body for route-owned 404". Advisory text reaches nobody.

# What changed

- `_validate_error_contract(rows, error_contract, contract)`: an error a DELIVERED contract of the
  project declares, asserted verbatim, is not an invented one (`_delivered_errors`); every step of
  a multi-step expectation is judged. The same second-list drift as the constraint gate that
  morning (`2026-11-16-onode60-two-gates.md`, "other gates … were not audited").
- Athena's task_complete: `BLOCKED` naming a contract gap ends the round with `⛔ BLOCKED …` when a
  save was refused in this round; with no refusal it is not taken on her word.

# How it is replayed

`evals/test_amend_one_report.py` §6 (the loop's own turn, with and without a refused save) and
`evals/test_athena_covers.py` (a delivered card's error; an invented one; a multi-step row).

# What it did not settle

An advisory that names the exact row that will fail is still only logged.
