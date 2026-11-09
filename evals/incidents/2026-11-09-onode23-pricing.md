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
