---
date: 2026-11-08
title: the security stack kept every attack's rows — 55 duplicate txn_ids, and ONODE-23's UNIQUE index never landed there
cards: [ONODE-23, ONODE-29, SEC-ONODE-14-1]
replay: evals/test_environments.py
guardrails:
  - artifact.test_rows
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
| ONODE-38 (the card that fixes the 9 rows) stopped at gate 2: "only 0 test cases (need >= 3)" | a card whose whole deliverable is other cards' rows has no CSV of its own | gate 2's minimum applies only to a card with its own acceptance layer; the chain's no-QA shortcut needs nothing to amend too; Artemis's NO-CSV guard says a maintenance card's own missing CSV is expected (`evals/test_cross_card_amend.py` §5h/§5i, `test_mobile_stacks` §6b) |
| ONODE-38 r2: the chain gave the test-maintenance card to Hephaestus ("Implement ONODE-38"); his DoD made him write a 234-line app test re-implementing the contract's oracle | `testcsv.approved` always starts a developer round | a maintenance card (`modifies.cards`, no acceptance id of its own) gets no Hephaestus round: the chain checks out the contract branch, opens its PR and hands it to gate 3, no LLM (`_deliver_contract_branch`, §5j) |
| ONODE-23's delivered spec: TC-015 asserted price 1500 against a row that says 500 ("the CSV is wrong"); TC-014 asserted a 503 only `if` the app answered 503 | spec fidelity checked statuses, details and body KEYS — never the values, never a condition around an expect | fidelity now requires each literal value the row states to be asserted in that case's own test (comments and expect messages do not count) and names an expectation under `if (...status()...)`; on today's delivered ONODE specs it names 9 cases (ONODE-15 TC-011, ONODE-16 TC-013/017, ONODE-23 TC-014/015, ONODE-29 TC-007/021/023/028) (`evals/test_spec_fidelity.py` §1c) |
| ONODE-23's revision (E11 → unit, TC-014 retired, TC-015 declared) rejected at gate 3 twice: "no evidence the delivered code implements…" | an LLM shown a contract-only diff keeps asking for code the diff cannot contain | a revision whose contract changes only `test_layers` / `modifies` / `obligation_ids` / `notes` (machine-checked against origin/main) is approved without the LLM (`BOOKKEEPING_KEYS`, §5g) |
| ONODE-23: deleting the retired TC-014 test was refused as "TC-013 CHANGED"; keeping it was refused by fidelity — no file satisfied both | `_spec_cases` slices a test up to the next one, so the next test's banner comment counted as the end of TC-013 | the delivered-test comparison ignores comments as well as whitespace and closers (§ spec amend scope, red on the old guard) |
| ONODE-23 r3: TC-014 deadlocked again — its row retired on main, a later revision re-set `modifies.cases` without it | a test's removal was allowed only by the CURRENT declaration | a delivered test whose row is no longer in the card's CSV on main may always be removed (the retirement passed gate 2) |
| ONODE-40 stopped at gate 2 ("0 test cases") although ONODE-38 had passed | "maintenance card" was defined as "no own acceptance obligation"; ONODE-40's rules sat at their default (acceptance) | one definition, `amend_scope.is_maintenance_card`: `modifies.cards` and no HTTP endpoint (SCRIPT only), used by the chain, gate 2 and Artemis's guard (§5h2) |
| ONODE-40: the publish was refused for ONODE-16 TC-013 and ONODE-29 TC-028 — delivered tests nobody touched, whose rows other revisions own | the publish-time fidelity check judged every test of every spec on the branch | judged by delta: a test new or changed vs origin/main, or whose CSV row changed; an untouched test under an untouched row is its own card's business (`_spec_problems`, `evals/test_spec_fidelity.py` §4b) |
| ONODE-40 merged with ONODE-29's TC-007/021/023 tests still on QA main (rows retired) | the green-round orphan check looked at the card's OWN spec only | it covers every spec the contract amends (`modifies.cards`) too |
| ONODE-40 r5: PR #284 (the three ONODE-29 tests removed) recorded tests.failed | the chain scanned the whole summary for "no test design CSV" — a maintenance card's report says exactly that about itself | the scan reads the summary's headline only; Artemis's own code already marks a round that did not pass (`evals/test_blocked_not_passed.py`) |
