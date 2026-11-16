# 2026-11-16 — the KB code sync asked the same questions every round, until the round died

## What happened

From 16:01 the Jenkins job `Olympus-KB-Sync` failed six rounds in a row (builds 226–231), each after
31 minutes: `tools.sync_registered_code` hit the daemon's 1800 s step limit. The exception left
`run_round`, so the drift checks after the code step never ran and no state file was written. The
only sign was the watchdog's "no kb_sync round for 3.4 h" in a session-start hook.

Nothing was wrong with the machine. The code step was doing this, every round:

| what | per round |
|---|---|
| files touched inside the lookback (Olympus's own repo, a day of commits) | 52 |
| LLM summary of **every** node of each touched file, changed or not | hundreds per large `agent.py` |
| card-matcher question for every unlinked node whose path **ends with the file's basename** | 262 nodes × 7 changed `agent.py` = 1,834 |
| answers remembered | 0 — "none of these" left no trace |

Apollo made 19,721 LLM calls that day (8.3 M input tokens, 1.6 M output — more output than any
other agent, eight times Hephaestus's), almost all of them questions it had already asked. A failed
round also lengthened the next round's lookback (`last_ok` catch-up), so it could not recover.

## Root causes

1. **A file sync re-derived everything.** `run_code_file_sync` summarised, embedded and re-chunked
   every node of the file. The answer to "what does this code do" cannot change while the code is
   the same.
2. **The matcher's "no" was never stored.** Only a match wrote anything (an IMPLEMENTS edge); 2,700
   of Olympus's 3,738 nodes are unlinked, most of them rightly, and each was asked about again on
   every sync of its file.
3. **`c.file_path ENDS WITH '<basename>'`.** "This file" was every file with that name — ten
   `agent.py` files answered for one.
4. **A timed-out step failed the whole round** instead of being a failed step.

## What changed

- `tools/sync_code_pipeline.carry_unchanged` — same node id + same snippet + same docstring + same
  value = the stored summary, embedding and chunks stand; only the line numbers are refreshed. A
  stored summary that is the summariser's failure text is never carried.
- `question_print` / `remember_asked` — the matcher's question is fingerprinted (the code's summary
  + the cards offered) and stored on the node as `map_asked`; the same question is not asked twice.
  It is asked again when the summary changes or a card never offered before comes near.
  `ask_llm_to_match` returns `None` for "no answer" (LLM failure, no JSON) so a failure is never
  remembered as a "no".
- `_file_spellings` — the exact-match pass and the matcher filter on the file's whole path.
- `run_kb_sync._default_runner` — a step that runs out of time returns exit 124 with its partial
  output; the round goes on, the state is written and names the step (`KB_SYNC_STEP_TIMEOUT_S`).

## Guardrails / evals

- `evals/test_code_sync_asks_once.py` — LLM and embedder counted against the real graph on
  throwaway nodes: a re-sync with one edited function summarises that function only; a second
  mapper pass asks nothing; a new card or a changed summary re-opens the question; a failed call
  does not; another file with the same basename is not read.
- `evals/test_kb_sync_daemon.py` — the real runner with a 2 s limit returns a verdict; a round with
  a timed-out code step still runs its drift checks and exits 1 (not 2).

## Still true

A FULL sync (`run_full_sync_pipeline`, a person's command) still re-derives everything on purpose.
A function deleted from a file still leaves its node behind — not touched here.
