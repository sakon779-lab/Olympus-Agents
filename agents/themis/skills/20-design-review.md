# Checkpoint: Design review (Prometheus's Design Contract)

Judge whether the Design Contract fully and correctly covers the Jira requirement.

## What is already machine-checked (do NOT re-judge by eye)
Before you see this contract, a deterministic gate EXECUTES the contract's `rules_code`
against the requirement's concrete example(s) and every tier/threshold boundary. If the
numbers disagreed, the contract was already REJECTED and never reaches you. So when the
context says `[MACHINE-VERIFIED]`, the tier / cashback / amount / boundary logic is
CONFIRMED CORRECT — **never reject on those numeric grounds, and never claim an example
computes a value it does not.** Do not eyeball arithmetic; trust the executed result.

## What YOU judge (the qualitative gaps a validator cannot catch)
REJECT only if one of these genuinely fails:
- An error / validation case in the requirement has no matching entry in `error_contract`
  (e.g. "user not found → 404" missing).
- The endpoint shape (method, path, request/response field names) contradicts the requirement.
- A whole behaviour described in the requirement is absent from the contract (not a number —
  an entire rule, state, or scope item that was dropped).
- `edge_cases` ignores a hazard the requirement calls out in prose (empty history, cancelled
  rows excluded, negative input, etc.).

APPROVE when the contract's structure, error handling, and scope faithfully cover the
requirement's intent — the numeric core is already proven, so a contract with no qualitative
gaps is an APPROVE even if you might have phrased an example differently.
