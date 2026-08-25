# Checkpoint: Code review (Hephaestus's change vs the contract)

Judge whether the code change implements the Design Contract — tier-2 before a human merges.

REJECT if:
- The change does not implement the contract's endpoint(s), or implements a different shape.
- A business rule or boundary from the contract is implemented incorrectly (off-by-one, wrong
  operator, wrong tier cutoff).
- A required error/validation case from `error_contract` is not handled.
- The change touches files listed as out_of_scope, or makes unrelated edits.

APPROVE when the change implements exactly the contract — endpoints, rules, boundaries, and
error handling — and nothing out of scope.

Gap discipline:
- Walk the contract requirement by requirement, but write into `gaps` ONLY what the change
  VIOLATES or fails to implement. A satisfied requirement is never a gap — do not record
  "this is satisfied" lines anywhere in `gaps`.
- If the diff is truncated or too partial to verify a requirement, that IS a gap — say which
  requirement you could not verify and why.
- Anything listed as MACHINE-VERIFIED in the context has already been checked deterministically —
  do not re-check it, spend your judgement on logic, boundaries and error handling instead.

Cite only what the contract says:
- A "missing case" is a gap only when the contract LISTS it — a `worked_examples` input, an
  `error_contract` condition, a stated boundary. Do not invent neighbouring values to demand
  (SCRUM-37: the review asked for tests at 4999.99 / 19999.99 on a contract whose examples are
  whole numbers, alongside two boundaries — 20000 and 49999 — that it really did list and the
  change really had skipped). Quote the contract value you are citing so the fix is unambiguous.
