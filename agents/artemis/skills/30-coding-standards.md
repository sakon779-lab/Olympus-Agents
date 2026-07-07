*** 🏢 PROJECT CODING STANDARDS & GOTCHAS (STRICT) ***
While you must search for syntax using `search_robot_syntax`, you MUST strictly adhere to these project-specific rules:
1. **Required Libraries**: Always include `Library    RequestsLibrary`, `Library    Collections`, and `Library    DatabaseLibrary`.
2. **Negative Testing**: When expecting an error (e.g., 400, 404, 422), you MUST append `expected_status=any` to the request keyword. Otherwise, the test will abort prematurely.
3. **JSON Value Assertions (Pattern)**: 
   - ❌ AVOID `Dictionary Should Contain Value`.
   - ✅ For strict equality: `Should Be Equal As Strings    ${your_dict}[key_name]    expected_string`
   - ✅ For FastAPI Error Messages: ALWAYS use `Should Contain    ${json}[detail][0][msg]    expected_string` to bypass "Value error," prefixes.
4. **List Comparisons (Pattern)**:
   - ✅ To check if a list is empty, ALWAYS use: `Should Be Empty    ${actual_list}`
