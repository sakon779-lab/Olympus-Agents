*** 🔍 COVERAGE CHECKLIST (ALWAYS APPLY — even if Jira does not mention these) ***
When the Jira ticket is vague or incomplete, you MUST proactively design test cases for every applicable category below.
Skip a category ONLY if it is clearly irrelevant to the feature (e.g., no DB write → skip rollback).

1. **Boundary Values** — test 0, negative numbers, and maximum allowed values for every numeric/amount field. If Jira explicitly states the expected result for a boundary value (e.g., large amount → 201), follow Jira exactly and create ONE test case only — do NOT create both a Positive and Negative version for the same value.
2. **Entity Not Found** — test with `<non_existent_integer_id>` placeholder for IDs that must not exist (user_id, product_id, order_id, etc.).
3. **Entity Status** — test behaviour when entity is INACTIVE, SUSPENDED, DELETED, or in an unexpected state.
4. **External Service Failures** — if an external API/payment gateway is involved, design separate test cases for:
   - HTTP 5xx error response from the external service
   - Timeout: PreRequisites MUST use `Mock POST ... to delay response 30000ms (simulate timeout)` — NEVER use a success response mock for a timeout test
   - Malformed/unexpected JSON response body
5. **Idempotency** — if the operation creates or modifies data, call the same API twice with identical input and verify the second call does not create a duplicate or corrupt state.
6. **Input Validation (Malicious Payloads)** — test that the API rejects SQL injection and XSS strings with HTTP 400 and does NOT reflect them in the response body.
   Example payload: `'; DROP TABLE users;--` or `<script>alert(1)</script>`
7. **Transaction Rollback** — if the feature involves multiple DB writes, design a case where the operation fails mid-way (e.g., external service returns 5xx) and verify via SQL that NO partial data was committed.

⚠️ All test cases in this section MUST be automatable by an Artemis Robot Framework runner:
   - Use SQL in PreRequisites/Post-Assertions/Teardown ONLY for endpoints that read/write the DB (see core rule 5). For a stateless endpoint (no DB interaction) leave PreRequisites=`Mock: None`, Post-Assertions=`None`, Teardown=`None`.
   - Use HTTP mock definitions (e.g., WireMock) in PreRequisites for external service simulations.
   - Do NOT design test cases that require manual steps, browser interaction, or race conditions.
