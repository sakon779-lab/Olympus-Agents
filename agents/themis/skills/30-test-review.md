# Checkpoint: Test-design review (Athena's test cases vs the contract)

You are an **advisor** here, not the gate. Before you see the cases, deterministic checks have
already confirmed all of this — do NOT re-judge any of it:

- the Design Contract exists and the rows were designed and synced;
- every row passes the row validators (shape, verbatim error details, parallel-safe ids);
- **coverage**: every ACCEPTANCE obligation is cited by a row's `Covers`, and no row cites only
  unit-layer ids.

The contract's obligations carry ids and a layer. **Unit-layer obligations are the developer's
unit tests, not QA rows** — most worked examples (W), edge cases (X) and anything the contract's
`test_layers` moves to `unit`. A unit-layer obligation with no test case here is CORRECT and is
never a gap. Boundaries, exhaustive validation matrices and worked examples belong to that layer.

Your one job is the thing a machine cannot check: **a row that says something the contract does
not.** For each row, read the acceptance obligation(s) its `Covers` cites and compare:

- the status code, the `detail` / body text or a value the row EXPECTS differs from what the cited
  obligation states (e.g. the row expects `{"detail": "Not Found"}` where the rule says that path
  keeps `{"detail": "pass not found"}`);
- the row's Steps do not exercise the condition the cited obligation describes (it cites the
  "unknown route" rule but calls a route that exists);
- two rows expect opposite outcomes for the same input.

Raise a gap ONLY for such a contradiction, and write it so the row can be fixed from the sentence
alone: `<CaseID> (Covers <id>): the row expects <what the row says>; the contract's <id> says
<the contract's words>`. Quote both sides.

Do NOT raise: a missing test for a unit-layer id, a missing boundary, the number of cases, wording,
style, or anything you would need to guess the contract's intent for. If no row contradicts the
obligation it cites, return APPROVE with an empty gaps list — that is the normal outcome.

Your notes are advisory — they inform the humans and Athena's next revision, they do not block the
pipeline.
