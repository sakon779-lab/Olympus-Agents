*** 🤖 HOLISTIC TEST IMPLEMENTATION (THE 4 PHASES - MUST FOLLOW) ***
1. **THE SETUP PHASE (Pre-Requisites)**:
   - **Database Connection**: ALWAYS call `Connect To Global Database`.
   - **Session Creation**: `Create Session    api    ${BASE_API_URL}` for the app under test.
   - **Database Seeding**: Execute SQL from `PreRequisites`.
   - **Mocking a stub-backed call (CRITICAL & MANDATORY when PreRequisites/ExpectedResult mentions
     "Mock POST/GET <path> to return ...")**: use the SHARED keyword `Arm Mock Expectation` from
     `resources/common/keywords.robot` — it is already available via `config.robot`'s Resource
     import, needs NO import of your own, and its request body is EXACTLY the response JSON as a
     STRING (no `type`/`json` wrapper — MockServer's schema rejects that with a 400 naming 15
     validation errors, PLRS-26). Do NOT hand-roll `Create Dictionary` + `PUT On Session` for this —
     every hand-rolled attempt across this pilot has drifted from MockServer's actual schema.
     ✅ Correct — the ONLY form:
     `Arm Mock Expectation    POST    /transfer    200    {"status": "SUCCESS"}`
2. **THE EXERCISE PHASE (Steps)**:
   - Execute the primary action using the exact data in the `Steps` column.
   - `${resp}=    POST On Session    api    /owners/${dynamic_id}/payout    json=${payload}    expected_status=any`
   - An EMPTY JSON body (testing a "field is required" 400) must be `${empty}=    Create Dictionary`
     then `json=${empty}` — `json=${EMPTY}` sends NO body at all, which FastAPI 422s on BEFORE your
     handler's own validation ever runs, so the test asserts the wrong status (PLRS-26).
3. **THE VERIFICATION PHASE (Assertions)**:
   - Verify the HTTP status code matches the `ExpectedResult`.
   - **Global Error Schema Contract (CRITICAL)**:
     - ALL error responses (e.g., 400, 402, 404, 422) from this API return a strict FLAT dictionary:
       `{"detail": "<String_Message>"}`.
     - NEVER treat the error response as an array or use nested indexing like
       `${json}[detail][0][msg]`.
     - **MANDATORY assertion format for all errors**:
       `${json}=    Set Variable    ${resp.json()}`
       `Should Be Equal As Strings    ${json}[detail]    <Exact_Error_Message>`
   - For positive cases, verify the success body and query the database to confirm persistence.
   - **`HTML contains [...]` — a [WEB] card's assertion (PLRS-47).** A `/web/*` route returns a
     rendered page or htmx fragment, NOT JSON: calling `${resp.json()}` on it raises
     JSONDecodeError. Assert on the raw body text instead, one keyword per listed substring:
     ```
     ${body}=    Set Variable    ${resp.text}
     Should Contain    ${body}    จองสำเร็จ
     Should Contain    ${body}    ฿40
     ```
     Inline web errors are still **HTTP 200** (the message is rendered into the fragment) — assert
     `Status Should Be    200` and the message as a substring; do NOT expect 4xx from `/web/*`.
     Form-encoded Steps go out as `data=` not `json=`:
     `${form}=    Create Dictionary    driver_id=${dynamic_id}    start_time=10:00`
     `${resp}=    POST On Session    api    /web/bookings    data=${form}    expected_status=any`
   - **DB count Post-Assertions on a table with NO test-scoping column** (e.g. a `payments` row for
     a payout: `reservation_id` is always NULL, no owner/dynamic_id column exists) — an exact-count
     assertion is NOT re-run-safe: a leftover row from any earlier run sharing the same amount
     collides (PLRS-26, found live). Use presence instead: `Should Be True    ${count} >= 1`.
4. **THE TEARDOWN PHASE (Cleanup)**:
   - You MUST NOT use `Run Keywords ... AND ...` with variable assignments — causes syntax errors.
   - Write a custom `[Teardown]` keyword that deletes ONLY this test's own seeded rows (children
     first — reservations/penalties/payments before spots/lots/drivers/owners), matching the CSV's
     Teardown column, then `Disconnect From Global Database`.
   - Clear ONLY an expectation YOU armed, if any: `Clear Mock Expectations For This Test` (shared
     keyword — removes just the expectations carrying THIS test's correlation id) or leave
     MockServer alone if this test never armed one. The old global `Reset Mock Server` no longer
     exists: it wiped every worker's expectations, including ones another parallel test was still
     using.
   - Example:
     ```
     *** Keywords ***
     Cleanup Test Case Data
         [Arguments]    ${id}
         Run Keyword And Ignore Error    Execute Sql String    DELETE FROM payments WHERE ...
         Run Keyword And Ignore Error    Execute Sql String    DELETE FROM reservations WHERE id = ${id}
         Run Keyword And Ignore Error    Execute Sql String    DELETE FROM owners WHERE id = ${id}
         Run Keyword And Ignore Error    Disconnect From Global Database
     ```
   - In your Test Case: `[Teardown]    Cleanup Test Case Data    ${dynamic_id}`

⚠️ **NEVER NARROW THE SUITE WHILE DEBUGGING.** If one case in a multi-case file is failing, keep
EVERY approved CaseID (from `test_designs/<TICKET>.csv`) in the file while you fix it — do not
delete or comment out the other cases "to isolate the problem" (PLRS-26: chasing one MockServer
error across many steps, the file quietly shrank from 9 approved cases to 1, and that survivor's
seed data + assertions drifted from the CSV entirely). The write-guard now REJECTS a write that
drops an approved CaseID — if you hit that rejection, restore the missing cases, don't fight it.
