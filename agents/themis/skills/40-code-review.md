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
