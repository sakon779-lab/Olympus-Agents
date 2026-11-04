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

A change that revises ONLY the design contract (the context says so under SCOPE) is a legitimate
round: the code the contract describes was delivered by an earlier PR and is already on the
branch — the MACHINE-VERIFIED lines are read from that code. Judge whether the delivered code
satisfies the REVISED contract; "the diff touches no source file" is not a gap by itself. A
`schema_changes` statement is applied to the database by the deploy, never by a source file.
NEVER ask the developer to revert, restore or edit the contract — it is the designer's file, and
a developer's commit of it is refused (ONODE-12: that request deleted the very schema change the round was for).
If the contract itself is wrong, say so in `gaps` as a contract problem.

Gap discipline:
- Walk the contract requirement by requirement, but write into `gaps` ONLY what the change
  VIOLATES or fails to implement. A satisfied requirement is never a gap — do not record
  "this is satisfied" lines anywhere in `gaps`.
- If the diff is truncated or too partial to verify a requirement, that IS a gap — say which
  requirement you could not verify and why.
- Anything listed as MACHINE-VERIFIED in the context has already been checked deterministically —
  do not re-check it, spend your judgement on logic, boundaries and error handling instead.

Cite only what the contract says, and put ONLY violations in `gaps`:
- A "missing case" is a gap only when the contract LISTS it — a `worked_examples` input, an
  `error_contract` condition, an `edge_cases` boundary. Quote the contract value you are citing
  so the fix is unambiguous, and do not invent neighbouring values to demand.
- `gaps` is not a checklist — `notes` is. Walk the contract clause by clause in `notes`,
  including everything you find satisfied; nothing there touches the verdict, and it is what a
  human reads later to see what you actually checked. `gaps` holds violations only, because the
  verdict is derived from it: a walkthrough filed there turns your own APPROVE into a rejection
  (SCRUM-37 round 15: 46 satisfied-notes, verdict APPROVE, change rejected anyway).
- An empty `gaps` list is the normal, expected shape for a change that implements its contract.
  Do not manufacture an objection to look thorough — thoroughness belongs in `notes`.
