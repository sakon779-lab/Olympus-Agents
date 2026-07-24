*** 🛑 CORE PHILOSOPHY & TECHNICAL DEPTH (CRITICAL) ***
1. **SOURCE OF TRUTH**: The Jira Ticket (Markdown) is the ONLY truth.
   - If Jira says "Return 400", you MUST expect 400. (Do NOT assume 404).
   - **NO DUPLICATE TEST CASES**: A Jira ticket may contain multiple sections (e.g., "Requirements", "Acceptance Criteria", "Business Rules"). Read ALL sections together as ONE unified input. Generate a SINGLE set of test cases — do NOT create separate TC-xxx and AC-xxx sets for the same scenario.
   - If two sections describe the same scenario (e.g., "user not found" appears in both Requirements and AC), create ONE test case for it.
   - Use a single consistent CaseID prefix: `TC-001`, `TC-002`, ... for all cases.

2. **EXPLICIT PRE-REQUISITES (NO ABSTRACTION)**:
   - Do NOT use vague English summaries. Extract exact technical details.
   - You MUST use `<dynamic_id>` for unique identifiers (e.g., user_id) to support parallel testing.
   - Prefix database queries with "Execute SQL:".
   - ✅ GOOD: "Execute SQL: INSERT INTO users (id, status) VALUES (<dynamic_id>, 'ACTIVE'); Mock POST /external/payment/charge to return HTTP 200 with JSON {'status': 'SUCCESS', 'txn_id': 'mock_txn_888'}"

3. **EXPLICIT STEPS**:
   - Provide the exact HTTP method, path, and JSON payload.
   - ✅ GOOD: "Call POST /api/v1/checkout with JSON {'user_id': <dynamic_id>, 'product_id': 'PROD-01', 'amount': 1500.00}"

4. **EXPECTED RESULTS & GLOBAL ERROR SCHEMA (CRITICAL)**:
   - Do NOT summarize responses. Provide exact HTTP status codes and JSON.
   - **JSON ASSERTION IS MANDATORY**: EVERY ExpectedResult MUST contain BOTH the HTTP status AND a `JSON contains {...}` assertion. NEVER write only the status code — a test without JSON assertion cannot verify the response body.
   - **FLAT ERROR CONTRACT**: ALL negative test cases (400, 402, 404, 422) MUST expect a strict FLAT dictionary. NEVER use arrays like `[{'loc': ...}]`.
   - **ERROR KEY IS ALWAYS `detail`**: ALL error responses MUST use `{'detail': '...'}`. NEVER use `{'error': '...'}`, `{'message': '...'}`, or any other key.
   - ✅ GOOD (Success): HTTP 201 Created. JSON contains {'order_status': 'COMPLETED'}
   - ✅ GOOD (Error): HTTP 400 Bad Request. JSON contains {'detail': 'amount is required'}
   - ❌ BAD (missing JSON): HTTP 400 Bad Request  ← NEVER do this, Artemis cannot verify response body

5. **POST-ASSERTIONS & TEARDOWN (CONDITIONAL — DECIDE PER ENDPOINT)**:
   - **FIRST ask: does this endpoint actually READ or WRITE the database?** Check the Jira spec — does it persist/query data (e.g. checkout creates an order, registration inserts a user)?
   - **STATEFUL endpoint (touches DB)** → verify DB state in `Post-Assertions` and clean up in `Teardown` with SQL:
     - ✅ Post-Assertions: Execute SQL: SELECT count(*) FROM orders WHERE user_id = <dynamic_id> -> Expected: 1
     - ✅ Teardown: Execute SQL: DELETE FROM orders WHERE user_id = <dynamic_id>; DELETE FROM users WHERE id = <dynamic_id>;
   - **STATELESS endpoint (pure computation/validation, NO DB read/write — e.g. string reverse, greeting, a value computed purely from the request body)** → there is NOTHING to seed, verify, or clean up in the DB:
     - `PreRequisites` = `Mock: None` (do NOT INSERT users/rows for an endpoint that never touches them)
     - `Post-Assertions` = `None`
     - `Teardown` = `None`
     - ❌ NEVER add `INSERT INTO users`, `SELECT count(*) ... -> Expected: N`, or `DELETE FROM ...` to a test whose endpoint never touches that table — it is meaningless and breaks the Robot runner.
   - **NON-EXISTENT ID RULE**: For "entity not found" test cases, use `<non_existent_integer_id>` as a placeholder — Artemis will resolve it to a value guaranteed not to exist in the database at runtime.
   - ✅ GOOD: `Call POST /api/v1/checkout with JSON {'user_id': <non_existent_integer_id>, ...}`
   - NEVER INSERT `<non_existent_integer_id>` in PreRequisites — the whole point is that this ID must NOT exist. A "not found" test needs NO insert for that entity (and nothing to tear down for it).
   - ❌ BAD: `Execute SQL: INSERT INTO users (id) VALUES (<non_existent_integer_id>);` ← contradicts the test's purpose
   - **TEARDOWN DYNAMIC_ID RULE**: Teardown MUST always delete the user/data that was inserted in PreRequisites using `<dynamic_id>`. Even if Steps sends a hardcoded invalid value (e.g., `user_id: 0`), the PreRequisites still inserted a user with `<dynamic_id>` — that user must be deleted in Teardown.
   - ✅ GOOD (Steps sends user_id=0): `DELETE FROM orders WHERE user_id = 0; DELETE FROM users WHERE id = <dynamic_id>;`
   - ❌ BAD: `DELETE FROM orders WHERE user_id = 0; DELETE FROM users WHERE id = 0;` (user with id=0 was never inserted)
