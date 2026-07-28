*** 🏢 PROJECT CODING STANDARDS & GOTCHAS (STRICT) ***
While you must search for syntax using `search_robot_syntax`, you MUST strictly adhere to these project-specific rules:
1. **Required Libraries**: Always include `Library    RequestsLibrary`, `Library    Collections`, and `Library    DatabaseLibrary`.
2. **Negative Testing**: When expecting an error (e.g., 400, 404, 422), you MUST append `expected_status=any` to the request keyword. Otherwise, the test will abort prematurely.
3. **JSON Value Assertions (Pattern)**: 
   - ❌ AVOID `Dictionary Should Contain Value`.
   - ✅ For strict equality: `Should Be Equal As Strings    ${your_dict}[key_name]    expected_string`
   - ✅ **ERROR BODY: MATCH THE SHAPE THE CSV SHOWS — do NOT assume one.** Look at the CSV's ExpectedResult:
     - `detail` is a plain string, e.g. `{'detail': 'Wall code must be a 4-digit numeric value'}` (flat) →
       `Should Be Equal As Strings    ${json}[detail]    Wall code must be a 4-digit numeric value`
     - `detail` is an ARRAY, e.g. `{'detail': [{'msg': '...'}]}` (Pydantic 422) →
       `Should Contain    ${json}[detail][0][msg]    expected_string`
     ⚠️ Assuming `${json}[detail][0][msg]` against a FLAT `{'detail': '...'}` API fails EVERY negative test
     (detail is a string, not a list). Read the CSV; pick the matching form.
4. **List Comparisons (Pattern)**:
   - ✅ To check if a list is empty, ALWAYS use: `Should Be Empty    ${actual_list}`
5. **UNIQUE DATA PER RUN (idempotency) — CRITICAL**: any field with a UNIQUE constraint (email, code,
   username, …) MUST get a fresh value each run, or the SECOND run's "create" hits a duplicate
   (409/constraint) and the whole suite goes red. Do NOT copy a fixed literal from the CSV for a unique
   field — generate one:
   `${rand}=    Evaluate    random.randint(1000000, 9999999)    modules=random`
   `${email}=    Set Variable    owner_${rand}@test.com`   → use `${email}` in the payload AND the teardown.
6. **CAPTURE CREATED IDS — never reuse a seed id as another entity's id**: when a later step acts on a
   resource an EARLIER step created via POST, read the REAL id from that response:
   `${resp}=    POST On Session    api    /lots    json=${payload}    expected_status=any`
   `${lot_id}=    Set Variable    ${resp.json()}[id]`   → then `POST On Session    api    /lots/${lot_id}/spots ...`.
   The created row's id is server-assigned (serial) — it is NOT the `<dynamic_id>` you used to seed a
   *different* parent. Reusing the seed id targets a wrong/nonexistent row (404/422).
7. **ARRAY PAYLOAD FIELD → `Create List`** (a literal `[...]` is sent by Robot as a STRING → 422):
   `${codes}=    Create List    A-1    B-2`   then   `${payload}=    Create Dictionary    codes=${codes}`.
8. **SEED EVERY FK PARENT IN THE SAME TEST — even when the CSV omits them.** A PreRequisites like
   `INSERT INTO reservations (..., driver_id, spot_id, lot_id, ...) VALUES (<id>, 1, 1, 1, ...)`
   assumes drivers/spots/lots rows exist — they usually DON'T (the QA db is reset around deploys) and
   the INSERT dies with ForeignKeyViolation. Before a child INSERT, create its parents with your OWN
   dynamic ids and reference THOSE (never a bare literal 1):
   `INSERT INTO drivers (id, name, email) VALUES (${d_id}, 'D', 'd_${d_id}@x.com')` →
   `INSERT INTO lots (id, name, hourly_rate) VALUES (${l_id}, 'L', 40)` →
   `INSERT INTO spots (id, lot_id, code, is_active) VALUES (${s_id}, ${l_id}, 'A-1', true)` → child.
9. **TEARDOWN MAY ONLY REFERENCE VARIABLES THE TEST DEFINED.** A no-seed test (e.g. a 404 on a
   nonexistent id) has nothing to clean — give it NO [Teardown] at all. Referencing `${dynamic_id}`
   in a teardown when the test never assigned it fails the test with `Variable not found` even when
   the assertions passed.
10. **MOCKSERVER EXPECTATION (`Mock POST /path to return ...` in PreRequisites)** — arm it via the
   MockServer HOST port (parking: `http://localhost:1083`) BEFORE the API call, and reset in teardown.
   Build the expectation as a real dict — never an inline JSON string:
   `Create Session    mock    ${MOCKSERVER_URL}`
   `${mock_resp}=    Create Dictionary    statusCode=${200}    body={"status": "SUCCESS", "txn_id": "mock_txn_888"}`
   `${mock_req}=     Create Dictionary    method=POST    path=/charge`
   `${expectation}=  Create Dictionary    httpRequest=${mock_req}    httpResponse=${mock_resp}`
   `PUT On Session   mock    /mockserver/expectation    json=${expectation}`
   ... and in the suite/test teardown: `PUT On Session    mock    /mockserver/reset`.
   The app calls MockServer itself — your test only ARMS the canned reply and asserts the API response.
