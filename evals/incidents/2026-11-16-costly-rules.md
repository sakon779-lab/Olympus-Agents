---
date: 2026-11-16
title: The two rules that cost ONODE the most tries — one was the detector's mistake, one a word with two meanings
cards: [ONODE-29, ONODE-31, ONODE-40, ONODE-46, OLY-47]
replay: evals/test_fake_oracle.py
guardrails:
  - artifact.contract_gates
  - review.design
  - artifact.acceptance_covers
---

# What happened

`python -m core.worked --costly ONODE` (the record of what rounds cost, built the day before) ranked
two rules far above the rest:

- Athena · `save_test_design` · "Covers only […] — the developer's unit layer": 61 tries, 4 rounds
  ended still refused.
- Prometheus · `save_design_contract` · "Fake oracle": 49 tries, 2 rounds got past it, 5 never did.

The request was to make their messages teach. Reading the rounds showed that was half the answer.

**Fake oracle.** Every distinct save the record holds as refused for it (12) was replayed through
the detector as it stood. Eight no longer tripped: three earlier fixes (declared error statuses,
mandated literals with spaces, a bound is not a key) had already repaired them, and their old cost
was still in the ranking. Four still tripped, and three of those were wrong:

- ONODE-29 (twice) and ONODE-31 compare the stored row with the request field by field. The only
  "key" was `if vehicle not in ("car", "motorcycle"): return None` — an allow-list. ONODE-29's
  round answered twelve refusals by rewriting its validation, because the refusal named values
  (`['12', 'car', 'motorcycle']`) and never a line.
- ONODE-40 maps an action to one fixed answer each. That one is a table, and stays refused.

**Covers.** ONODE-46's four tries were all one refusal: `[TC-024] Covers only ['B5', 'B10'] … Drop
this row`. TC-024 was a DELIVERED row whose rules a revision had moved to the unit layer. It was
not among the rows Athena sent; it is judged because the contract declares it, and a save that
leaves a delivered row out keeps it verbatim. She "dropped" it by leaving it out, four times, until
she found `{"CaseID": "TC-024", "retire": true}` herself. ONODE-50's round, which the record also
counts against this rule, ended `BLOCKED: contract gap` — the exit the message gives. That one was
the rule working.

# What changed

- `core/rules_sandbox._lookup_keys`: an allow-list is validation, not a key — `not in` against two
  or more constants, in an `if` whose body leaves at once without naming an answer. One allowed
  value, `==`, a dict key and a subscript still count.
- `lookup_table_oracle` returns `key_lines` / `answer_lines`: the source lines the verdict rests on.
  Prometheus's refusal quotes them, says an invented label is not what the endpoint returns, and
  says validation is not what the refusal is about. Themis's gate-1 gap carries the lines too.
- Athena's unit-only refusal says which kind of row it is — DELIVERED (judged even when not sent;
  leaves only with `retire`) or new this round (leave it out) — and names a business rule the
  contract moved to unit by `test_layers`. The crowded-error refusal says which of its rows are
  delivered. The text is the same for the delivered file and the new one, so an amendment is still
  judged by its delta.
- `--costly` prints the day a rule last stood in a round's way and takes `--days`: a repaired rule
  keeps its old cost in a 45-day window, so the date is read before the number.

# How it is replayed

- `evals/test_fake_oracle.py`: ONODE-29's and ONODE-31's real oracles are not tables; ONODE-40's
  shape still is, with the quoted lines; the exemption's four edges.
- `evals/test_athena_covers.py` §3: delivered / new / unknown wording, the delta property, and a
  clone that cannot be read changes the wording only.
- Replay of the record after the change: 12 refused saves, 1 still refused (ONODE-40).

# What it did not settle

No live round has run since. Whether the new texts cut the tries is a number the record will show
after the next ONODE cards; `python -m core.worked --costly ONODE --days 7` is the check.
