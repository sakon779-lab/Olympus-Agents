*** 🏢 PROJECT CODING STANDARDS & GOTCHAS (STRICT) ***
While you must search for syntax using `search_robot_syntax`, you MUST strictly adhere to these project-specific rules:

0. **CASE NAMES USE THE CSV's ID VERBATIM — `TC-001_…`, WITH A HYPHEN.** The write-guard matches
   your Test Case names against the approved CSV's CaseIDs, and it matches literally. Naming a case
   `TC_001_…` with an UNDERSCORE means the guard finds none of them and reports that you dropped
   every approved case — while your file actually contains all of them (PLRS-55 lost most of a round
   to that, concluding its output was being truncated and splitting the file into chunks). Copy the
   CaseID exactly as the CSV spells it, then append the description:
   `TC-001_Verify_API_accepts_overnight_booking`.

0b. **PUT SHARED SETUP IN A KEYWORD — never repeat the seed block in all 17 cases.** Every case
   needing the same fixture (owner -> driver -> lot -> spot, a session, a mock) calls ONE keyword
   that does it and RETURNS the ids; the test body then holds only what is unique to that case.
   This is not just style: a suite that repeats eight INSERT lines per case does not FIT in one
   reply, the ```robot block gets cut off mid-line, and nothing is written at all. Factor first and
   the whole suite fits comfortably.
   ```robot
   *** Keywords ***
   Seed Booking Fixture
       [Documentation]    owner -> driver -> lot -> spot; returns the ids the tests need.
       ${id}=    Evaluate    random.randint(1000000, 2000000000)    modules=random
       ${driver}=    Evaluate    ${id} + 1
       ${lot}=       Evaluate    ${id} + 2
       ${spot}=      Evaluate    ${id} + 3
       Execute Sql String    INSERT INTO owners (id, name, email) VALUES (${id}, 'Seed Owner', 'owner_${id}@test.com')
       ...
       RETURN    ${driver}    ${lot}    ${spot}    ${id}
   ```
   Then each case is three lines of setup: `${driver}  ${lot}  ${spot}  ${id}=    Seed Booking Fixture`.

0c. **A CSV OVER ~10 ROWS IS WRITTEN IN BATCHES — `write_file` once, then `append_file`.** Even a
   well-factored suite runs out of reply budget eventually, and the failure is silent and total: the
   ```robot fence never closes, the action JSON after it is never written, nothing executes, and
   sending the same file again truncates at the same line. PLRS-98 burned a whole round on a
   24-row CSV that way — three identical attempts, three truncations, zero bytes written.
   - reply 1 → `*** Settings ***` + `*** Variables ***` + `*** Keywords ***` + the first **6–8**
     cases, then `{ "action": "write_file", "args": { "file_path": "tests/<suite>/<TICKET>.robot" } }`
   - reply N → the **next 6–8 cases ONLY** (no Settings, no Keywords, nothing already written),
     then `{ "action": "append_file", "args": { "file_path": "<the same path>" } }`
   - repeat until every CSV row has a case, then run the suite once.
   8 cases is the ceiling, not the target — a batch that feels comfortably short is the right size.
   Batching is not a fallback for when a write fails; count the CSV rows FIRST and plan the batches
   before writing a line.
   ⚠️ Keep the dynamic-id range WIDE (`1000000, 2000000000`). A narrow range like `1000, 9999`
   collides across cases and across suites once Jenkins runs everything together.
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
10. **MOCKSERVER EXPECTATION (`Mock POST /path to return ...` in PreRequisites) — USE THE SHARED
   KEYWORD, never hand-roll the JSON.** `resources/common/keywords.robot` provides it (imported via
   your project config Resource):
   `Arm Mock Expectation    POST    /charge    200    {"status": "SUCCESS", "txn_id": "mock_txn_888"}`
   ... BEFORE the API call. The expectation is SCOPED automatically to this test's correlation id
   (`X-Request-Id`), which `Create Global API Session` puts on every request the test makes — so
   two tests arming the same path never collide, and a test that forgot to arm gets a loud 404
   instead of quietly matching someone else's stub. You do NOT pass the id; it is minted for you.
   ⚠️ This only works through `Create Global API Session` — a hand-rolled
   `Create Session    api    ${BASE_API_URL}` sends no correlation id, so the armed expectation
   matches nothing and the app 500s. Always use the shared session keyword.
   **CSV→Robot translation is ONE line** — `Mock POST /X to return HTTP N with JSON {...}` in
   PreRequisites becomes exactly `Arm Mock Expectation    POST    /X    N    {...}`. NEVER
   hand-roll it (`Create Session mock_api ...` + `PUT On Session ...` = wrong format + an alias
   the write guard now rejects).
   ⚠️ The APP calls MockServer itself — your test only ARMS the canned reply, then calls the API and
   asserts ITS response. Do NOT add header/body matchers to the expectation (the app's outbound call
   won't carry your test headers — it will never match), do NOT build httpRequest/httpResponse dicts
   yourself (a string statusCode = 400 from MockServer), and do NOT call MockServer where the app
   should be called.
11. **IMPORT ONLY YOUR PROJECT'S `config.robot` — NEVER `common/keywords.robot` alongside it.**
   config.robot already Resources the shared keywords and defines every `${BASE_API_URL}` / `${DB_*}`
   variable. Importing both defines every shared keyword TWICE ("Keyword with same name defined
   multiple times" on each call), and redefining config variables in your `*** Variables ***`
   section is a recursive-definition error. Your Settings = the Libraries you need + exactly ONE
   Resource line (the project config).
12. **EVERY KEYWORD YOU CALL MUST EXIST — never invent one.** The shared set: `Connect To Global
   Database`, `Disconnect From Global Database`, `Create Global API Session`, `Arm Mock
   Expectation`, `Clear Mock Expectations For This Test`, `Clear Mock Expectations For Path`,
   `Get Mock Requests With Header`, `Current Request Scope`,
   and `Cleanup Parking Test Data    ${dynamic_id}` (the STANDARD [Teardown] for a test that seeded rows with <dynamic_id>: per-row DELETEs children-first + disconnect — parallel-safe). Need a custom helper? Define it ONCE in a
   `*** Keywords ***` section in YOUR test file. Every write is machine-checked with
   `robot --dryrun`: an undefined or duplicate keyword is REJECTED at write time with Robot's own
   error before any live run is wasted.
13a. **MODERN ROBOT SYNTAX ONLY (RF 5+)** — your pretraining memory skews OLD; these are the
   current forms (when unsure, `search_robot_syntax` FIRST, never guess):
   - FOR: `FOR    ${x}    IN    @{list}` … body … `END` — NO `:FOR`, NO backslash `\\`
     continuations, and the variable count must match the values per iteration.
   - Keyword return value: `RETURN    ${value}` — `[Return]` is deprecated.
   - Conditionals: `IF    <cond>` … `ELSE` … `END` (inline IF exists; `Run Keyword If` is legacy).
   - Debug `Log To Console`/`Log Dictionary` loops do NOT belong in a committed test — assert,
     don't print.
13. **`Evaluate` is PYTHON 3** — `${dynamic_id}=    Evaluate    random.randint(100000, 999999)    modules=random`
   is the one true idiom. `modules=__builtin__` is Python 2 and dies with ModuleNotFoundError
   (it's `builtins` in py3 — but you almost never need it: arithmetic like `${id} + 1` needs NO
   modules argument at all).
14. **HTTP header values MUST be strings.** RequestsLibrary raises
   `InvalidHeader ... must be of type str` on an int: build headers with the value interpolated
   as text — `Create Dictionary    X-Test-Id=${dynamic_id}` is fine (Robot passes it as str),
   but `Evaluate`-built dicts must wrap it: `str(${dynamic_id})`.
16. **TIME PLACEHOLDERS in CSV — materialize ONCE per test, in Python:**
   - Time-window (PLRS-24 report): `<now>`, `<now_minus_Nm>`, `<now_plus_Nm>` → ISO-8601 UTC.
     `${to}=    Evaluate    datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')    modules=datetime`
     `${from}=    Evaluate    (datetime.datetime.utcnow() - datetime.timedelta(minutes=60)).strftime('%Y-%m-%dT%H:%M:%SZ')    modules=datetime`
   - Calendar-date (PLRS-25 daily-summary): `<today>`, `<today_minus_Nd>`, `<today_plus_Nd>` → YYYY-MM-DD.
   - Month (PLRS-26 payout): `<this_month>` → YYYY-MM.
   - 🕐 **A CALENDAR PLACEHOLDER MEANS THE BUSINESS DAY, WHICH IS Asia/Bangkok (+07:00).**
     PLRS-56 made the API interpret `date`/`month` as a THAI calendar day/month, so the test
     vocabulary has to name the same day the API does. Stamp with an explicit fixed offset —
     never the host clock, never bare UTC:
     ```
     ${tz}=       Evaluate    datetime.timezone(datetime.timedelta(hours=7))    modules=datetime
     ${today}=    Evaluate    datetime.datetime.now($tz).strftime('%Y-%m-%d')   modules=datetime
     ${month}=    Evaluate    datetime.datetime.now($tz).strftime('%Y-%m')      modules=datetime
     ```
     `utcnow()` is now WRONG for these: between 00:00 and 07:00 Thai it names YESTERDAY's Thai
     date, so the query asks for a day the seeds do not belong to. (Bare `date.today()` /
     `datetime.now()` are wrong for a different reason — they follow whatever clock the runner
     happens to sit in; Jenkins nightly #20 failed 3 PLRS-25 cases at 05:06 that way. The write
     guard still rejects those, and `+07:00` here is the business rule, not the host's zone.)
   - Anchor seeds to the SAME Thai boundary so a case cannot drift with run time:
     `date_trunc('day', NOW() AT TIME ZONE 'Asia/Bangkok') AT TIME ZONE 'Asia/Bangkok' + INTERVAL '3 hours'`
     is 03:00 Thai today — deliberately 20:00Z YESTERDAY, which is how a boundary case is built by
     construction instead of by luck. `NOW() - INTERVAL 'N hours'` proves nothing: whether it
     crosses a date depends on what time the suite happens to run.
   Interpolate into the URL / JSON body. Materialize AFTER the SQL seeds ran (placeholders and
   seeds share one clock read: seed first, stamp second). NEVER type a literal date/time.
   - ⏱️ **KEEP THE CSV'S OFFSETS. If you must retime a seed, keep ≥30 s clear of a rounding
     boundary.** Every duration in this API is `ceil(seconds/60)`, so a seed on a whole minute
     rounds UP the instant any latency elapses — that is exactly why the CSV writes
     `'29 minutes 30 seconds'` and not `'30 minutes'`. The half-minute is the margin; do not
     "simplify" it away, and do not shift it onto the boundary from the other side.
     Two traps make this easy to get wrong by accident:
     - **In Postgres only the FIRST field of an interval takes the sign.**
       `INTERVAL '-20 minutes 30 seconds'` is **-19:30**, not -20:30 — it reads as -20 min **+**
       30 s. To go further back, add: `'-20 minutes -30 seconds'`.
     - **`NOW()` is the TRANSACTION timestamp.** Two `NOW()` calls in the same transaction return
       the SAME instant. A case that lands on exactly 9.0 minutes and needs `ceil` to give 10 is
       passing only because the seed statements happen to commit separately; batch them and it
       returns 9. PLRS-48's TC-012 shipped in exactly that state — green, and one transaction
       boundary away from red.
15. **SURGICAL TEARDOWN (parallel-ready): delete ONLY the rows YOUR test seeded.** Execute the
   CSV's Teardown SQL as written — the convention is per-row
   `DELETE FROM <table> WHERE id = ${dynamic_id}` children-first (penalties → sessions →
   reservations → spots → lots → drivers → owners). NEVER "improve" it into TRUNCATE — that wipes
   rows belonging to tests running in PARALLEL and resets serial counters under them. When every
   seeded row used the same <dynamic_id>, `Cleanup Parking Test Data    ${dynamic_id}` is the
   equivalent one-liner. For MockServer use `Clear Mock Expectations For This Test` — it removes
   only what THIS test armed. There is deliberately no global-reset keyword any more.

15b. **A SUITE THAT CANNOT BE ISOLATED TAGS ITSELF `serial`.** The regression job runs two lanes:
   suites tagged `serial` run first and alone, everything else runs under pabot. Rule 15 makes a
   suite safe to parallelise; this rule is for the cases where no amount of care can, because the
   hazard belongs to the ENDPOINT rather than the test:
   - it calls something that scans or mutates the whole table regardless of who seeded the rows
     (`POST /bookings/sweep-noshows` — PLRS-21)
   - it must arm a mock with a wildcard matcher, so it would answer another suite's traffic
     (`request_id=ANY` on /charge — PLRS-59 TC-005)
   Add `Force Tags    serial` in `*** Settings ***` and say in the suite Documentation WHICH call
   is the reason. Do not reach for it to make a flaky suite pass: flakiness from a shared counter
   is fixed with a lower-bound assertion plus a check on your own rows (rule 15), and tagging it
   serial to avoid that just hides the assertion bug and makes the whole run slower.
