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
