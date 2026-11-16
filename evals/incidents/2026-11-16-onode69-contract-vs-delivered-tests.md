# 2026-11-16 — ONODE-69: the contract and the delivered tests said opposite things, and the developer had no way to say so

## What happened

ONODE-69 ("the schema comes from db/changelog alone") removes `ensureSchema()` from
`src/server.ts` and deletes the `migrations/` folder. Two things stood in its way, one after the
other.

**Gate 2 counted rows instead of reading the contract.** The contract has ONE acceptance
obligation (B7: the API behaves as before). Athena saved one row, then two; gate 2 answered "only
N test case(s) synced (need >= 3)" three times with identical gaps and the chain stopped for a
person. Her own save gate refuses a row that cites anything but an acceptance id, so a third row
could not exist.

**Then the developer hit a contradiction nobody could resolve.** Six test files already on
origin/main read exactly what the card removes:

- `tests/onode-31-txn-id-mismatch-audit.test.ts` asserts `src/server.ts` CONTAINS
  `DROP CONSTRAINT IF EXISTS payment_attempts_outcome_check` (5 tests);
- five files `readFileSync` from `migrations/0002..0004` (131 tests red at import).

The same contract said "every existing test passes with no expectation edited". Hephaestus ran the
suite with the change in place, saw the red, put the old code back — correctly: the shared rule is
"a delivered test is the spec; changing a delivered expectation needs the contract to declare it"
— delivered the part that could be delivered (`startup.ts`, 7 tests, PR #85) and wrote the
conflict, file by file, into his summary and the PR body. The Definition of Done refused
`task_complete` three times for the nine obligations he could not prove and the round FAILED. The
diagnosis was right and went nowhere.

## Root causes

1. Gate 2's minimum was a constant (`MIN_TEST_CASES` = 3) applied to every contract.
2. **A contract had no way to declare that a delivered test of the PROJECT repo changes.** QA rows
   had `modifies.cases` / `modifies.cards`; the developer's own delivered tests had nothing, so the
   rule "needs the contract to declare it" named a declaration that did not exist.
3. **The developer had no verb for "the contract contradicts what ships".** His skill said to put
   "contract gap: …" in the summary; the DoD does not read summaries and the chain does not either.
   (The same shape as ONODE-60's `contest_defect` and Athena's `BLOCKED: contract gap`.)
4. The card itself (written by Claude) carried the contradiction: "delete migrations/" and "no
   expectation edited" in one acceptance list. No gate reads a card for that.

## What changed

- **Gate 2**: the minimum is `min(MIN_TEST_CASES, number of acceptance ids)` — one acceptance id
  is one row. Coverage of every acceptance id is still judged by the Covers rules.
- **`modifies.unit_tests`** (`core/contract_gap.py`): `{"<test file>": "<what it asserts after
  this card>"}`. Shape judged with the rest of `modifies`; `contract.unit_tests_on_main`
  (Prometheus's save) refuses a path that is not a test file on origin/main. `revise_design_contract`
  merges it path by path. The developer's first message lists the declared files as this round's
  work; the "pinned test" escalation no longer tells him to leave them alone.
- **`report_contract_gap(obligation_ids, delivered_tests, reason)`** (Hephaestus,
  `tool.contract_gap_evidence`). The evidence is opened: each id is an obligation of the contract;
  each file is a test on origin/main, not already declared, that **a run of this round showed
  red** (the loop records the red files of every failing run). The round ends
  `↩️ CONTRACT GAP — nothing delivered` with one machine line per gap.
- **The chain** (`_contract_gap_events`): the gap is ONE `design.requested` for Prometheus, with
  both ways out (declare the tests, or change the obligation). A second gap on the card after the
  revision stops for a person, with a comment on the card (`MAX_DEV_CONTRACT_GAPS`).
- The DoD's "obligations not proven" refusal and the pinned-test hint both name the verb.

## Guardrails / evals

- `evals/test_cross_card_amend.py` §5h — one acceptance id + one row is approved; none is refused
  with the real number; three ids keep the floor of three.
- `evals/test_contract_gap.py` — the declaration's shape and the on-main check; red files read off
  vitest and pytest output (a passed file is not evidence); every refusal of the evidence; the real
  loop ending ONODE-69's round on the gap; the chain's one revision and the second-time stop; the
  next round with the tests declared.

## First live use (the same evening) — the check knew less than the claim

Round 3 used the verb at once. Hephaestus deleted `migrations/`, ran the suite, and named the five
delivered test files it showed red. The evidence check answered "has not been RED in a test run of
this round" for three of them: it read the model's copy of the run (`truncate_middle`: head 800 +
tail 1,500 characters), and only two of the five files were inside that slice. He reported the two
the check accepted, Prometheus declared exactly those two, and the next developer round stopped on
the other three — a second gap, which by the one-revision rule is a person's.

- `run_sandbox_command` keeps the last run's FULL output (`_LAST_RUN`); the red files of a failing
  run are read from it (`_full_run_output`).
- An accepted gap now names any other delivered test file the round showed red that no gap carries
  ("report them now — the contract's author declares only the files a gap names").
- `evals/test_contract_gap.py` §4b runs the real `run_command` on an output long enough to be cut
  and proves both halves.

The family is "a detector must see more than what it checks": the check and the claim were both
built from one run, and the check had the smaller copy.

## Not done

A hard write guard on delivered test files (refuse an edit of an undeclared delivered test) was
left out: the loop cannot tell "added a test to a delivered file" from "changed a delivered
expectation" without diffing test bodies, and Hephaestus followed the rule from the prompt alone.
