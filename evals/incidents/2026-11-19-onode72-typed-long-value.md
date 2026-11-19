# ONODE-72 — a length boundary typed out, twelve times (19 Nov 2026)

**Card:** `POST /passes/{id}/cancel` — the first card with `schema_changes` + `schema_rollback` since
ONODE declared Liquibase. Its rules include "reason longer than 200 characters → 400".

**What happened.** Prometheus read the code and the changelog well (13 turns), then wrote a worked example
for the 201-character boundary by TYPING the value. The model did not stop at 201: it typed `ก` until the
8192-token output cap. The ```json fence never closed, so the save saw no contract block, and the loop said
"Error: the design contract JSON block was missing below the action." — twelve times, identical, until
max_steps. Nothing was saved; the chain ended at the first agent.

**Three faults, none the model's alone:**
1. The message was wrong: the block was not missing, it was CUT. A model told "missing" sends it again.
2. That path was outside the one rejection counter (`_count_rejection`), like the card-literal path before
   ONODE-68 — so no escalation at the third, no BLOCKED stop at the sixth.
3. Nothing said how to write a long value. Ares learned `{{repeat:A:5000}}` on 16 Nov; the designer had no
   equivalent.

**Fixed:**
- `core/parser.cut_in_a_block` / `typed_long_value` — a reply with an unclosed fence that ends in a run of
  40+ of one character was typing a value out.
- Prometheus (`_cut_reply_message`): says CUT at the output limit, names the run, and says to write the
  length as an input of its own (`"reason_length": 201`) that `rules_code` judges; the reply kept in history
  is folded (`shown_unreadable`); the path is counted with every other save refusal.
- Athena's cut-reply message gives the same advice for a row (`reason = 'ก' × 201 characters`).
- Prometheus skill 10: "A LENGTH BOUNDARY IS WRITTEN AS A LENGTH, NEVER TYPED."

**Eval:** `evals/test_example_fields.py` (cut-reply section).
