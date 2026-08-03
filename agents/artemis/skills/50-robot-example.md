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

Example_Unique_Data_Capture_Id_And_List_Payload
    [Documentation]    The 3 patterns Artemis most often gets wrong — copy these EXACTLY:
    ...                (a) a UNIQUE value for a unique field so re-runs don't 409,
    ...                (b) capturing a created row's server-assigned id from the response,
    ...                (c) an array payload built with Create List (never a literal [...]).
    Create Session    api    ${BASE_API_URL}
    # (a) unique value for a UNIQUE-constrained field (email) — do NOT copy a fixed literal from the CSV
    ${rand}=    Evaluate    random.randint(1000000, 9999999)    modules=random
    ${email}=    Set Variable    owner_${rand}@test.com
    ${owner_payload}=    Create Dictionary    name=Owner A    email=${email}
    ${owner_resp}=    POST On Session    api    /owners    json=${owner_payload}    expected_status=any
    Status Should Be    201    ${owner_resp}
    # (b) capture the SERVER-ASSIGNED id — it is NOT a value you chose
    ${owner_id}=    Set Variable    ${owner_resp.json()}[id]
    ${lot_payload}=    Create Dictionary    name=Lot A    owner_id=${owner_id}    wall_code=1234
    ${lot_resp}=    POST On Session    api    /lots    json=${lot_payload}    expected_status=any
    ${lot_id}=    Set Variable    ${lot_resp.json()}[id]
    # (c) array field -> Create List (a literal ['A-1','B-2'] is sent by Robot as a STRING -> 422)
    ${codes}=    Create List    A-1    B-2
    ${spot_payload}=    Create Dictionary    codes=${codes}
    ${spot_resp}=    POST On Session    api    /lots/${lot_id}/spots    json=${spot_payload}    expected_status=any
    Status Should Be    201    ${spot_resp}
    [Teardown]    Delete Owner By Email    ${email}

*** Keywords ***
Cleanup Test Case
    [Arguments]    ${id}
    Execute Sql String    DELETE FROM orders WHERE user_id=${id}
    Execute Sql String    DELETE FROM users WHERE id=${id}
    Disconnect From Global Database

Delete Owner By Email
    [Arguments]    ${email}
    Connect To Global Database
    Run Keyword And Ignore Error    Execute Sql String    DELETE FROM owners WHERE email = '${email}'
    Disconnect From Global Database
```

*** 🏁 CONCURRENT / RACE CASES (when the CSV says "Fire ... CONCURRENTLY") ***
Robot has no built-in parallel-request keyword — do NOT invent one (`concurrent_fire_...` is a
NameError) and do NOT call it sequentially (a sequential replay passes against the BROKEN code and
proves nothing). The working pattern is ONE `Evaluate` that maps both payloads over a
ThreadPoolExecutor, so both requests are submitted before either is waited on:

```robot
Fire Two Bookings Concurrently
    [Arguments]    ${p1}    ${p2}
    ${results}=    Evaluate
    ...    [[r.status_code, r.json()] for r in concurrent.futures.ThreadPoolExecutor(max_workers=2).map(lambda kw: requests.post('${BASE_API_URL}/bookings', json=kw, timeout=15), [$p1, $p2])]
    ...    modules=concurrent.futures,requests
    RETURN    ${results}
```

Rules that make this correct:
- **raw `requests.post` inside the threads, never `POST On Session`** — a RequestsLibrary session
  is NOT thread-safe; sharing one across threads corrupts connections.
- `$p1` / `$p2` (no braces) passes the actual dict objects into the Evaluate namespace;
  `${p1}` would interpolate text and break.
- **assert the SET of outcomes, never the order**: the winner is whichever transaction takes the
  lock first, a coin flip. `sorted(r[0] for r in $results)` == `[201, 409]`, then pick the winner
  and loser with `next(r[1] for r in $results if r[0] == 201/409)` and assert their bodies.
- the decisive, order-independent proof is the DB count from the CSV's Post-Assertions
  (e.g. exactly 1 SOFT_LOCKED row on the spot) — always keep it.

*** 🔀 REDIRECT CASES (CSV says "HTTP 303 ... Location = /some/path") ***
A form post that signs someone in answers `303` + `Location` + `Set-Cookie`, never a 2xx body.
RequestsLibrary FOLLOWS redirects by default, so what comes back is the LANDING page's 200 and the
303 is gone — PLRS-85's Artemis spent a whole round searching for this. Turn following off:

```robot
Signup Redirects To The Requested Page
    ${data}=    Create Dictionary    name=สมชาย    email=a_${rand}@qa.plrs.test
    ...    phone=0812345678    password=12345678    next=/web/bookings/new
    ${resp}=    POST On Session    api    /web/signup    data=${data}
    ...    expected_status=any    allow_redirects=${False}
    Should Be Equal As Integers    ${resp.status_code}    303
    Should Be Equal    ${resp.headers}[Location]    /web/bookings/new
    # to assert the LOGGED-IN page, carry the cookie the redirect set into a separate GET
    ${jar}=    Create Dictionary    plrs_session=${resp.cookies}[plrs_session]
    ${page}=    GET On Session    api    /web    cookies=${jar}    expected_status=any
    Should Contain    ${page.text}    ออกจากระบบ
```

Rules:
- `allow_redirects=${False}` — Robot's boolean, not the string. Without it a 303 row can NEVER
  pass, and "fixing" the row to expect 200 would be inventing a different test (forbidden).
- A 3xx body is EMPTY: never `Should Contain ${resp.text}` on a redirect. Assert the header.
- `data=` for a form post (`json=` sends JSON and a /web/ form endpoint answers 422).
- `${resp.headers}[Location]` / `${resp.cookies}[name]` are the accessors — no `Get From
  Dictionary`, no deprecated `Get Request`.
