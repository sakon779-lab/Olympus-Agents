# ONODE-72 — a new foreign key breaks a delete the project already does (19 Nov 2026)

**Card:** `POST /passes/{id}/cancel` with a new table `pass_cancellations`. The card said: "the quarantine
script (ONODE-17) that moves rows out of passes must keep working". The contract copied that sentence into
`business_rules`, and its `schema_changes` created `pass_id integer NOT NULL REFERENCES passes(id)` — no ON DELETE.

**The chain was green end to end:** gate 1, gate 2 (21 rows; the advisor found nothing), mutation check, gate 3
auto-merge (node-demo PR #90), Liquibase update on three environments, smoke, QA 409/409, red team 67 probes,
0 findings, card Done.

**What was wrong.** `src/scripts/quarantine_blank_txn_id.ts:39` runs `DELETE FROM passes WHERE
length(btrim(txn_id)) = 0`. A legacy pass with a blank txn_id can still be cancelled (it is ACTIVE and its plate
matches); after that the quarantine's DELETE fails on `pass_cancellations_pass_id_fkey`. Proven on the QA
database inside a transaction that was rolled back. No test cancels a legacy pass and then quarantines it — the
rule was written down and nobody had a way to see it was false.

**Rule:** `contract.fk_vs_parent_deletes` (`core/fk_deletes.py`) at Prometheus's save — for each foreign key the
contract's `schema_changes` adds without ON DELETE, `git grep` origin/main for `DELETE FROM <parent>` in code
(docs, contracts, tests, the changelog and comment lines run nothing). Each such file is a problem unless an
ON DELETE clause is given or an obligation names the file and the child table. The first draft read the repo's
markdown and contracts too and named 16 places for ONODE-72; code-only, it names exactly the one above.

**The defect itself** goes back through the chain as a fix card (ONODE-74).

**Eval:** `evals/test_fk_deletes.py`.
