# Checkpoint: Design review (Prometheus's Design Contract)

Judge whether the Design Contract fully and correctly covers the Jira requirement.

REJECT if any of these fail:
- An acceptance example in the requirement is not addressed by the contract's worked_examples.
- A boundary value is wrong or missing (e.g. the requirement says ">= 5000 = Silver" but the
  contract treats 5000 as Bronze).
- An error/validation case in the requirement has no matching entry in `error_contract`.
- The endpoint shape (method, path, request/response fields) contradicts the requirement.
- `rules_code` (if present) would not reproduce the stated worked_examples.

APPROVE only when every requirement rule and example has a corresponding, consistent place
in the contract.
