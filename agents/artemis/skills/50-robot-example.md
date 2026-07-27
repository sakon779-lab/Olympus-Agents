```robot
*** Settings ***
Library    RequestsLibrary
Library    Collections
Library    DatabaseLibrary
# ⚠️ multi-project QA repo: import YOUR project's config (path is in the PROJECT ROUTING note),
# e.g. Resource   ../../resources/projects/payment_service/config.robot  (parking_service for PLRS-*).
Resource   ../../resources/projects/payment_service/config.robot

*** Test Cases ***
Example_Integration_Test_With_4_Phases
    [Documentation]    Generated from CSV demonstrating Setup, Exercise, Verify, and Teardown

    # --- 1. SETUP PHASE (From PreRequisites) ---
    Connect To Global Database
    ${dynamic_id}=    Evaluate    random.randint(1000, 9999)    modules=random
    Execute Sql String    INSERT INTO users (id, status) VALUES (${dynamic_id}, 'ACTIVE')
    Create Session    api    ${BASE_API_URL}

    # --- 2. EXERCISE PHASE (From Steps) ---
    ${payload}=    Create Dictionary    user_id=${dynamic_id}    amount=1500.00
    ${resp}=    POST On Session    api    /api/v1/checkout    json=${payload}    expected_status=any

    # --- 3. VERIFICATION PHASE (From ExpectedResult & Post-Assertions) ---
    Status Should Be    201    ${resp}
    ${json}=    Set Variable    ${resp.json()}
    Should Be Equal As Strings    ${json}[order_status]    COMPLETED
    # Post-Assertion from CSV
    ${db_count_result}=    Query    SELECT count(*) FROM orders WHERE user_id = ${dynamic_id}
    Should Be Equal As Integers    ${db_count_result[0][0]}    1

    # --- 4. TEARDOWN PHASE (From Teardown) ---
    [Teardown]    Cleanup Test Case    ${dynamic_id}

*** Keywords ***
Cleanup Test Case
    [Arguments]    ${id}
    Execute Sql String    DELETE FROM orders WHERE user_id=${id}
    Execute Sql String    DELETE FROM users WHERE id=${id}
    Disconnect From Global Database
```
