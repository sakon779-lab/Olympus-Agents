---
date: 2026-11-08
title: the security stack kept every attack's rows — 55 duplicate txn_ids, and ONODE-23's UNIQUE index never landed there
cards: [ONODE-23, ONODE-29, SEC-ONODE-14-1]
replay: evals/test_environments.py
guardrails:
  - artifact.test_rows
  - deploy.schema_ritual
---

# What happened

Every deploy since ONODE-23 reported "could not create unique index passes_txn_id_unique —
duplicates on passes: txn_id='race-txn'" for the security stack, and nobody removed them. The
person asked the right question: the atomic rule says every test prepares and cleans up its own
data — why is anything left?

The functional suite does clean up, row by row: Athena's rows carry a Teardown, Artemis runs it
in `finally`, and its stack is wiped by nothing else. The **security stack** has no such tests. Ares
attacks through the API (there is no delete endpoint), reads the database read-only by design, and
its attacks on the code BEFORE a fix leave exactly the rows the hole produces (RACE1 ×28,
BURST1 ×11). A replay with a constant stubbed id added ×9 more. 129 passes, 55 of them in 9
duplicate groups. txn_id itself is the payment gateway's reference — in production the gateway
issues a unique one; on QA a stub returns whatever the test told it to, and a constant there is a
collision by construction.

| signal | cause | rule now |
|---|---|---|
| the security stack accumulates every attack's rows | its users cannot clean up row by row | `environments.<kind>.fresh: true` = `docker compose down -v` before every deploy, schema history replayed; never the functional project (`core/environments.py`) |
| a stub hands the system a constant id | test data chose `txn_1`, `race-txn`, `txn-replay-9` | Athena: a Mock reply's `*_id` must carry `<dynamic_id>` (`_validate_parallel_safe`); Ares: an `arm` `*_id` must carry `{{run}}` |
