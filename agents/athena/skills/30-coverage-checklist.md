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
6. **Input Validation (Malicious Payloads)** — send SQL injection and XSS strings, but the expected result MUST follow the endpoint's OWN spec (spec-first, do NOT blanket-expect 400):
   - If the field has format/type rules the payload violates (e.g., numeric id, enum) → expect the spec's error (usually 400) and assert the payload is NOT reflected in the response body.
   - If the field accepts ANY non-empty string (e.g., a text echo or a value computed from free text) → a malicious string is a VALID input: expect the spec's normal success response (e.g., 200 with computed result), and assert the payload is NOT echoed back unescaped and nothing is executed.
   Example payload: `'; DROP TABLE users;--` or `<script>alert(1)</script>`
7. **Transaction Rollback** — if the feature involves multiple DB writes, design a case where the operation fails mid-way (e.g., external service returns 5xx) and verify via SQL that NO partial data was committed.
8. **Enumerated Error Contract** — if the ticket enumerates distinct invalid inputs (e.g., null value, missing field, empty string, whitespace-only), create ONE test case PER enumerated input, even when several share the same status code or message. They exercise different code paths (validation vs parsing) and are NOT duplicates.

⚠️ All test cases in this section MUST be automatable by an Artemis Robot Framework runner:
   - Use SQL in PreRequisites/Post-Assertions/Teardown ONLY for endpoints that read/write the DB (see core rule 5). For a stateless endpoint (no DB interaction) leave PreRequisites=`Mock: None`, Post-Assertions=`None`, Teardown=`None`.
   - Use HTTP mock definitions (e.g., WireMock) in PreRequisites for external service simulations.
   - Do NOT design test cases that require manual steps, browser interaction, or race conditions.
