---
date: 2026-11-09
title: ONODE-23 re-stated the pass pricing ONODE-8/12 own, wrong in examples AND rules_code; every gate passed
cards: [ONODE-23, ONODE-8, ONODE-12]
replay: evals/test_cross_card_amend.py
guardrails:
  - contract.delivered_oracles_agree
---

# What happened

ONODE-23 (txn_id idempotency on POST /passes, 6 Nov 2026) carried its own `rules_code`, with
`rates = {"car": 500, "motorcycle": 100}`, and worked examples priced from those rates. The deployed
app and the delivered contracts ONODE-8/12 price a car at 1500 a month. The rules-as-code gate compares
a contract's examples against the same contract's `rules_code`. Both were wrong in the same way, so
they agreed, and the gate passed.

During the run, Artemis met 1500 for TC-015 (car, 1 month) and disputed the CSV's 500. Athena then
removed price from the row instead of fixing the source. The spec kept a header comment about a CSV
defect that no longer existed. Fixing it waited three days, listed under "minor".

# What changed

- `core/oracle_agreement.disagreements`: for every delivered contract with `rules_code` on the same
  endpoint, run its `expected()` on this contract's worked-example inputs. A value that two or more
  delivered oracles agree on, and that none of them computes the way this contract does, is refused
  at Prometheus's save (`contract.delivered_oracles_agree`).
- An example that sets a non-null input the delivered oracle never reads is skipped, because that
  input is the card's new dimension (for example, the stored pass a replay returns).
- A card the contract declares it changes (`modifies.cards`) gets no vote.

Scan of the 69 contracts in three repos: it flags ONODE-23 alone (W1, W3, W4, W5), and every one of
those flags is real.

# The revision round

The new gate worked. Prometheus's first revision was refused with the four example prices named, and it then
corrected them to 1500 and 5760. All three corrected replies ended `…"ACTIVE"}}}}}`, which is five closers for
six openers. The round ended with "3 turns with no action JSON". `core/parser._close_unbalanced` now restores
at most two missing closers, and only when the text ends on a closer outside any string, so a reply cut off
mid-value is never "repaired" (`evals/test_parser_dsml.py` §4c). The real reply now parses as
`revise_design_contract`.

Run two ended BLOCKED, and Prometheus's own diagnosis was right: two verbs were missing.

- `replace: {"W1": "{\"input\": …}"}`: every worked example arrived as a JSON-encoded string, and the
  structure gate refused it. `_apply_revision` now decodes an item into an object when the field holds objects.
  A string that does not decode stays as it was sent.
- `set: {"rules_code": "LAST_CODE_BLOCK"}`: the placeholder reached the rules-as-code gate unchanged
  (NameError). The loop now injects the ```python block on the revise path too, the same way save does.

# After QA passed

Ares recorded SEC-ONODE-23-2 (medium): no UNIQUE index on passes.txn_id. The functional DB had the index
and the security DB did not. Hermes deploys an extra environment by replaying every delivered card's
schema_changes. It judged that batch against the CURRENT card's breaking_changes only, and ONODE-31's DROP
CONSTRAINT (the widened outcome CHECK) carries its justification in ONODE-31's contract. The whole batch
was refused on every deploy, so the fresh security stack never had the backstop, and the perf stack had
the same problem ("❌ schema: dropping a constraint needs a matching breaking_changes"). Fix:
`environments._breaking_history`. The replayed history now carries every delivered card's
breaking_changes (`evals/test_environments.py` §3c). On the real ONODE history, the 10 statements validate.
- Aegis closed SEC-ONODE-23-2 when its replay came back CLOSED, but fix card ONODE-45 stayed in To Do and still asked the team
  to build a backstop that already existed. `close_finding` now closes a fix card that was never built,
  with the reason. The chain's close, which runs after the fix card passed QA (`card_delivered=True`), and a
  card that is already finished are left untouched.

# ONODE-46 (same day): an annotated re-declaration is still the delivered error

ONODE-46 re-declared POST /passes's eleven delivered errors as `… (POST /passes) — UNCHANGED from
ONODE-23 → 400 "vehicle is required"`. `_inherited_proofs` matched only word for word, so it found
none, and the DoD refused task_complete three times with all the work done. Now, on an endpoint both
cards design, an E obligation is identified by its (status, detail), and the compat gate already keeps
those verbatim (`evals/test_tdd_obligations.py`). On the real branch, all 36 ids are covered.
