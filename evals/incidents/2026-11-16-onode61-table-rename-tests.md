---
date: 2026-11-16
title: Three acceptance tests renamed the shared passes table, and another card's test died on it
cards: [ONODE-61, ONODE-60, ONODE-58]
replay: evals/test_acceptance_on_qa.py
guardrails:
  - tool.no_shared_schema_change
  - contract.acceptance_on_qa
---

# What happened

ONODE-61's code was merged and deployed and its fix worked. Artemis's QA round ended
`BLOCKED — RED ELSEWHERE: ONODE-58: TC-011`; the card's one automatic cross-card revision was
already spent, so the chain stopped for a person. The JSON report had the reason: TC-011 failed
twice on `relation "passes" does not exist`, with three more tests flaky.

Three delivered-or-pending tests prove "the database throws → 500 internal error" the same way:

    await db.exec(`ALTER TABLE passes RENAME TO passes_fault_${dynamicId}`);   // … then back

ONODE-58 TC-009 (written that morning), ONODE-60 TC-016 and ONODE-61 TC-024. For as long as one
of them holds the rename, every other test in the fully-parallel suite has no `passes` table.
With one such test the suite was flaky; with three, a test failed its retry too.

The rule existed — as prose. The designer's skill has said since ONODE-10 that a fault-only error
("the database raises") goes to `unit` in `test_layers`, and the comment on `not_on_qa` said such a
fault "is NOT claimed computable — the dispute route names it". Four delivered contracts followed
the skill (ONODE-10, 32, 35, 46). The three contracts written on 16 Nov did not, and nothing
refused them.

# What changed

- `test_obligations.fault_only`: a declared 5xx whose condition is a fault of the service's own
  internals. Measured on every delivered ONODE contract: it reads exactly the seven such errors
  and none of the gateway ones. Such an error is a UNIT obligation by default (`obligations`), so
  the three delivered contracts read right without a revision; put at the acceptance layer by
  hand it is refused at the designer's save (`contract.acceptance_on_qa`).
- Athena / gate 2 (`_validate_no_schema_change`): a row whose `Execute SQL:` alters, drops or
  truncates is refused. Over the 378 delivered ONODE rows it refuses the two rename rows and
  nothing else (ONODE-4's `'; DROP TABLE passes;--` is a payload sent to the API).
- Artemis (`_spec_schema_problems`, in the fidelity hook): a test this round wrote or changed that
  alters schema through the database fixture is named on write and blocks publishing.
- Guardrail `tool.no_shared_schema_change`, declared by Athena and Artemis.

# How it is replayed

`evals/test_acceptance_on_qa.py` §2b.

# What it did not settle

The two delivered tests (ONODE-58 TC-009, ONODE-60 TC-016) are still on QA main and the suite is
flaky until a card retires them. ONODE-61's TC-024 row is on main; its test is not.
