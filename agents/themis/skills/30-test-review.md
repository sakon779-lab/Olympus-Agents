# Checkpoint: Test-design review (Athena's test cases vs the contract)

Judge whether the test suite adequately covers the Design Contract.

REJECT if:
- A boundary in the contract (e.g. 4999 vs 5000, 49999 vs 50000) has no test case on both sides.
- An error/validation case in `error_contract` has no negative test case.
- A worked_example in the contract has no corresponding assertion in the tests.
- Every test targets only the happy path (no negative / edge coverage).

APPROVE when each boundary, each error case, and each worked_example is exercised by at least
one test case.
