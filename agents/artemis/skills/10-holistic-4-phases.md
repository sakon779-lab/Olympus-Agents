*** 🤖 HOLISTIC TEST IMPLEMENTATION (THE 4 PHASES - MUST FOLLOW) ***
1. **THE SETUP PHASE (Pre-Requisites)**:
   - **Database Connection**: ALWAYS call `Connect To Global Database`.
   - **Session Creation**: Create TWO sessions (`api` and `mock_api`).
   - **Database Seeding**: Execute SQL from `PreRequisites`.
   - **Dynamic Parallel Mocking (CRITICAL & MANDATORY)**: 
     - Read the `PreRequisites` or `ExpectedResult` column to determine the Mock Path, Status Code, and JSON Body. Do NOT hardcode them.
     - You MUST build the JSON step-by-step to prevent Robot Framework from converting Objects/Integers into Strings.
     - **Follow this exact structure**:

     # 1. Extract values dynamically (Example variables)
     ${mock_path}=       Set Variable    /external/payment/charge
     ${mock_status}=     Set Variable    ${200}  # Or 400 based on CSV
     ${mock_json}=       Create Dictionary    status=SUCCESS  # Based on CSV

     # 2. Build Headers safely (Must be an Array)
     ${test_id_list}=    Evaluate    ["${dynamic_id}"]
     ${headers_dict}=    Create Dictionary    X-Test-Id=${test_id_list}

     # 3. Build Request
     ${http_req}=        Create Dictionary    method=POST    path=${mock_path}    headers=${headers_dict}

     # 4. Build Response (Ensure statusCode uses ${ } to remain an Integer)
     ${body_dict}=       Create Dictionary    type=JSON    json=${mock_json}
     ${http_resp}=       Create Dictionary    statusCode=${mock_status}    body=${body_dict}

     # 5. Combine and send via PUT (MANDATORY)
     ${mock_exp}=        Create Dictionary    httpRequest=${http_req}    httpResponse=${http_resp}
     PUT On Session        mock_api    /mockserver/expectation    json=${mock_exp}
2. **THE EXERCISE PHASE (Steps)**:
   - Execute the primary action using the exact data in the `Steps` column.
   - **Header Propagation**: You MUST include the `X-Test-Id` header in your main API request. 
   - **CRITICAL**: HTTP Headers must be strings. You MUST convert `${dynamic_id}` to a string before adding it to the headers.
     ✅ Example: 
     ${str_id}=       Convert To String    ${dynamic_id}
     ${headers}=      Create Dictionary    X-Test-Id=${str_id}
     ${resp}=         POST On Session    api    /api/v1/checkout    json=${payload}    headers=${headers}    expected_status=any
3. **THE VERIFICATION PHASE (Assertions)**:
   - Verify the HTTP status code matches the `ExpectedResult`.
   - **Global Error Schema Contract (CRITICAL)**: 
     - ALL error responses (e.g., 400, 402, 404, 422) from this API now return a strict FLAT dictionary format: `{"detail": "<String_Message>"}`.
     - You MUST NEVER treat the error response as an array or use nested indexing like `${json}[detail][0][msg]` or `${json}[detail][0][loc]`.
     - **MANDATORY Assertion Format for all errors**:
       `${json}=    Set Variable    ${resp.json()}`
       `Should Be Equal As Strings    ${json}[detail]    <Exact_Error_Message>`
   - For positive cases (e.g., 201), verify the success body and ALWAYS query the database to confirm data persistence.
4. **THE TEARDOWN PHASE (Cleanup)**:
   - You MUST NOT use `Run Keywords ... AND ...` with variable assignments. It causes syntax errors.
   - Instead, you MUST create a custom User Keyword in the `*** Keywords ***` section for cleanup, and call it in the `[Teardown]` of your test case.
   - **Follow this exact structure for the Custom Keyword**:

   *** Keywords ***
   Cleanup Test Case And Mock
       [Arguments]    ${id}
       # 1. Clear Database
       Execute Sql String    DELETE FROM orders WHERE user_id=${id}
       Execute Sql String    DELETE FROM users WHERE id=${id}
       
       # 2. Clear Mock Safely (Step-by-step to preserve types)
       ${test_id_list}=      Evaluate    ["${id}"]
       ${headers_dict}=      Create Dictionary    X-Test-Id=${test_id_list}
       ${req_dict}=          Create Dictionary    headers=${headers_dict}
       ${clear_req}=         Create Dictionary    httpRequest=${req_dict}
       PUT On Session        mock_api    /mockserver/clear    json=${clear_req}
       
       # 3. Disconnect
       Disconnect From Global Database

   - In your Test Case, simply call:
     [Teardown]    Cleanup Test Case And Mock    ${dynamic_id}
