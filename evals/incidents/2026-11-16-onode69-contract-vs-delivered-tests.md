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

## Rounds 4–8 — what each one still found

The card took eight chain rounds. Each stopped on a different thing, and none of them was the
developer's or the designer's judgement:

| round | stopped on | what changed |
|---|---|---|
| r4 | the designer's first patch declared the tests and was refused by an unrelated check; his second carried only that fix and was published without the declaration | `revision.answers_developer_gap`: the gap a revision was requested for is kept (`logs/chain/contract_gaps.json`) and the save is judged against it; a refused patch says NOTHING of it was applied |
| r4 | the developer pipes his runs (`npx vitest run 2>&1 \| tail -60`): five gap reports refused as "not red" | red files are read off the output's failure lines (marker first, then the file), whatever the exit code |
| r5 | the same pipes: the red-first guard never saw a red and refused his source write twelve times, to max_steps | `run_sandbox_command` runs a piped TEST run as two steps — the filter decides what is shown, the test run's exit code is the result |
| r5 | gaps named the files one of his own runs happened to show: 2, then 1, then 3 | `report_contract_gap` runs the stack's whole suite itself and refuses a gap that leaves out a delivered test that run shows red |
| r6 | the developer's force pushes had erased every contract revision from the branch; main got the first draft | see `2026-11-16-onode69-force-push-erased-revisions.md` |
| r6 | three re-worded unit rules had new ids and no layer: QA rows were written for rules about the repo's files | `carry_layers`: a rule replaced in place keeps the layer of the rule it replaces |
| r7 | repairing those layers moved 3 of 4 acceptance ids to unit — `revision.acceptance_kept` refused it five times | a person's call: the gate was set to advisory for that one process (`OLYMPUS_POLICY_REVISION_ACCEPTANCE_KEPT`); the gate itself is unchanged |

r8: design revision → gate 1 → contract PR merged → deploy (Liquibase: functional and perf up to
date, the fresh security database built from the changelog alone) → QA 375/375 → card Done → red
team round finished, 35 probes, 0 findings. `src/server.ts` has no schema SQL and `migrations/` is
gone from main.

## Not done

A hard write guard on delivered test files (refuse an edit of an undeclared delivered test) was
left out: the loop cannot tell "added a test to a delivered file" from "changed a delivered
expectation" without diffing test bodies, and Hephaestus followed the rule from the prompt alone.
