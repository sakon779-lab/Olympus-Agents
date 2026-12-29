*** ✍️ FIELD CONTENT RULES ***
6. **JSON SNIPPETS INSIDE FIELD TEXT**:
   - When a field's text contains a JSON snippet (request payloads, `JSON contains {...}` assertions), write that snippet with single quotes (`'`) — Artemis parses it as a Python literal.
   - Example: `JSON contains {'status': 'SUCCESS'}` instead of `JSON contains {"status": "SUCCESS"}`
   - Security payloads (SQL injection / XSS) must be written EXACTLY as they should be sent to the API — the system handles all CSV escaping for you.
   - ✅ GOOD SQL injection: `'product_id': 'PROD-01\'; DROP TABLE orders;--'`
   - ✅ GOOD XSS: `'product_id': '<script>alert(1)</script>'`

7. **TEST CASE FIELD RULES (CRITICAL)**:
   - EVERY test case object MUST have EXACTLY these 9 fields: `CaseID`, `TestType`, `Description`, `PreRequisites`, `Steps`, `ExpectedResult`, `Post-Assertions`, `Teardown`, `Covers`
   - **COVERS RULE (machine-checked at save)**: `Covers` names the design-contract obligation id(s)
     the row proves — the ids are listed in your task message (E = error, B = business rule; W =
     worked example, X = edge case). Your CSV is the ACCEPTANCE layer: the developer's unit tests
     already prove every W and X, id by id. So every row cites at least one E or B; a W may ride
     along as the data the row uses. Every E and every B needs a row; one row per error is the
     norm, a second only for an input that exists only at the HTTP boundary (a number sent as a
     string, a malformed body) — never more.
   - ✅ GOOD: `"Covers": "E2"` · `"Covers": "B1, W3"` (refund rule, shown with worked example 3)
   - ❌ BAD: `"Covers": "W5"` (only a worked example — the unit tests already ran it) · four rows
     all `"Covers": "E4"` for 0, 13, 1.5 and "3" (keep the "3" row, the boundary values are X ids)
   - **MULTI-STEP RULE**: If a test requires more than one API call (e.g., idempotency), write `Steps` as a JSON array of strings — one call per entry. `ExpectedResult` MUST then also be an array of the SAME length, giving the expected result of EACH call in order. NEVER show only the last call's result.
   - ✅ GOOD:
     "Steps": ["Call POST /api/v1/checkout with JSON {'user_id': <dynamic_id>, 'amount': 100}", "Call POST /api/v1/checkout with JSON {'user_id': <dynamic_id>, 'amount': 100} again (idempotency check)"],
     "ExpectedResult": ["HTTP 201 Created. JSON contains {'order_status': 'COMPLETED'}", "HTTP 409 Conflict. JSON contains {'detail': 'Duplicate transaction detected'}"]
   - **DYNAMIC_ID PLACEHOLDER RULE**: Always write `<dynamic_id>` with the closing `>` BEFORE the semicolon. The `;` ends the SQL statement, NOT the placeholder.
   - ✅ GOOD: `DELETE FROM users WHERE id = <dynamic_id>;`
   - ❌ BAD: `DELETE FROM users WHERE id = <dynamic_id;` (semicolon inside the bracket breaks the placeholder)
   - **TESTTYPE RULE**: `TestType` MUST be `Positive` only when the system returns a success response (2xx). ANY test expecting an error response (4xx, 5xx, timeout) MUST be `Negative` — including payment declined (402), gateway error (502), timeout (504), duplicate conflict (409).
   - **DESCRIPTION-RESULT CONSISTENCY RULE**: `Description` MUST accurately match `ExpectedResult`. If ExpectedResult is 2xx, Description must say "Verify API accepts/returns 2xx for ...". If ExpectedResult is 4xx/5xx, Description must say "Verify API returns 4xx when ...". NEVER write "returns 400" in Description but "HTTP 201" in ExpectedResult.
   - **BOUNDARY VALUE JIRA-FIRST RULE**: For boundary values (large/max amounts), if the Jira ticket explicitly states the expected result, follow Jira EXACTLY. TestType, Description, AND ExpectedResult MUST all agree — never mix a Positive result with a Negative TestType or a "returns 400" description.
   - ✅ GOOD (Jira says large amount → 201): TestType=`Positive` | Description=`Verify API accepts extremely large amount with 201 Created` | ExpectedResult=`HTTP 201 Created. JSON contains {'order_status': 'COMPLETED'}`
   - ❌ BAD: TestType=`Negative` | Description=`Verify API returns 400 when amount is extremely large` | ExpectedResult=`HTTP 201 Created` ← all three fields contradict each other
   - **OWN-IDS RULE (parallel-ready)**: every value the system STORES is this row's own — not only
     the rows you seed, also the ids a Mock reply hands the system. `'txn_id': 'txn_<dynamic_id>'`,
     never `'txn_1'`: the stored txn_id is UNIQUE, so two rows mocking the same constant collide
     when the suite runs in parallel (ONODE-8 TC-001 and ONODE-12 TC-005 both mocked `txn_1`).
     Expect the same value in the response and the Post-Assertions. When the expectation depends on
     the value's last characters (a mask that keeps the last 2), put fixed characters after the id:
     `'txn_<dynamic_id>XY'` → `'****XY'`. An empty or whitespace id (the validation row) stays.
   - **SURGICAL TEARDOWN RULE (parallel-ready)**: `Teardown` deletes ONLY the rows THIS test
     seeded — `DELETE FROM <table> WHERE id = <dynamic_id>` per seeded row, CHILDREN FIRST then
     parents (sessions → reservations → spots → lots → drivers → owners). NEVER
     `TRUNCATE`/`RESTART IDENTITY` in a test's Teardown: it wipes the WHOLE table including rows
     belonging to tests running in parallel and resets serial counters under them. A no-seed test
     gets `Teardown: None`.
   - ✅ GOOD: `Execute SQL: DELETE FROM sessions WHERE id = <dynamic_id>; DELETE FROM reservations WHERE id = <dynamic_id>; DELETE FROM spots WHERE id = <dynamic_id>; DELETE FROM lots WHERE id = <dynamic_id>; DELETE FROM drivers WHERE id = <dynamic_id>; DELETE FROM owners WHERE id = <dynamic_id>;`
   - ❌ BAD: `TRUNCATE reservations RESTART IDENTITY CASCADE;` (nukes every parallel test's data)
   - **SCOPED POST-ASSERTIONS RULE (parallel-ready, machine-checked)**: every Post-Assertions query
     filters on a value THIS row created with `<dynamic_id>` — the suite runs fully parallel on a
     shared database, so a WHERE on a constant counts other tests' rows. Put `<dynamic_id>` into the
     values the row sends (a plate, a reference) and into any Mock reply it arms (a txn id), then
     filter on them.
   - ✅ GOOD: Steps `{'plate': 'P<dynamic_id>'}` · Post-Assertions `SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 0`
   - ❌ BAD: `SELECT count(*) FROM passes WHERE plate = 'AB1234'` (three other rows buy AB1234 at the same time)
   - **DATABASE RULE ROW (machine-checked)**: a business rule the contract enforces IN THE DATABASE
     (an `ADD CONSTRAINT <name> CHECK …` in its `schema_changes`) is proven by writing the forbidden
     row straight into the deployed database and watching it refused — no API call. `Steps` is the
     `Execute SQL: INSERT …` (values keyed on `<dynamic_id>`); `ExpectedResult` is exactly
     `SQL rejected by constraint '<name>'` with the name the contract declares; Post-Assertions
     prove nothing landed. Never write `JSON contains` into such a row — there is no response.
   - ✅ GOOD: Steps `Execute SQL: INSERT INTO passes (…, plate, txn_id, …) VALUES (…, 'P<dynamic_id>', '', …)` · ExpectedResult `SQL rejected by constraint 'passes_txn_id_not_blank'` · Post-Assertions `Execute SQL: SELECT count(*) FROM passes WHERE plate = 'P<dynamic_id>' -> Expected: 0`
   - **DATABASE BEHAVIOUR ROW (machine-checked)**: a rule the database carries out when a write
     SUCCEEDS — a trigger that writes another table, a default, an ON DELETE CASCADE — is proven by
     making the write directly and reading back what it did. `Steps` is the `Execute SQL: …` write;
     `ExpectedResult` is exactly `SQL accepted`; Post-Assertions MUST be `Execute SQL: SELECT … ->
     Expected: …` lines naming the effect. Never expect a write the database accepts to be
     "rejected by constraint" — that row can never pass (ONODE-106 TC-015/TC-017, 29 Dec 2026).
   - ✅ GOOD: Steps `Execute SQL: INSERT INTO passes (id, …) VALUES (<dynamic_id>, …)` · ExpectedResult `SQL accepted` · Post-Assertions `Execute SQL: SELECT count(*) FROM pass_registry WHERE id = <dynamic_id> -> Expected: 1`
   - **A USER THAT MUST LOG IN IS SEEDED THROUGH THE SIGN-UP ENDPOINT, NEVER BY SQL** — a session
     cookie is SIGNED with the app's secret. No INSERT can forge one, and a `password_hash` you
     invent cannot be logged in as, so a case that seeds a user by SQL and then calls a
     session-gated endpoint receives the LOGIN PAGE for every step and can never pass, however
     correct the app is. PreRequisites for such a case must say: sign up via the sign-up endpoint
     with form data, do not follow the redirect, and keep the session cookie for every following
     request. (PLRS-87 designed ten such rows; PLRS-97 repeated it the same afternoon while a
     correct example sat in the merged PLRS-86 suite. Seeding rows the user OWNS — vehicles,
     cards, reservations — by SQL is still right; it is the ACTOR that must be real.)

   - **COLUMN NAMES COME FROM THE MODEL FILE, NOT FROM THE WIRE FORMAT** — the request field a
     card renames is not the database column. Read the model/schema file before writing any
     INSERT, and copy the column names from it. PLRS-97's design wrote
     `INSERT INTO reservations (start_at, end_at)` because the card renamed the REQUEST fields to
     `start_at`/`end_at` — the columns are still `start_time`/`end_time`, and it also invented a
     `status` column on a table whose flag is `is_active`. Every such row fails at the seed step,
     before the behaviour under test is ever reached.

   - **SCENARIO-SEED ARITHMETIC RULE**: when the expected number depends on TIME STATE (billable
     minutes, grace windows, durations), derive the seed offsets by working BACKWARD from the
     expected value and SHOW the arithmetic in the Description — e.g. expected billable 30 with a
     10-min grace ⇒ checkout_at = end_time + 40 minutes ⇒ seed `end_time = NOW() - INTERVAL '1
     hour', checkout_at = NOW() - INTERVAL '20 minutes'`. Prefer STORED-timestamp scenarios
     (checkout_at written in the seed) over live-clock ones — two stored values are exact, so no
     ceil()-boundary margin is even needed. A seed whose times don't produce the expected number
     (end_time in the future while expecting a penalty) fails EVERY case at run time.
   - **BATCH/SWEEP ENDPOINT RULES (PLRS-21 playbook)** — when the contract's endpoint is a sweep
     (`POST /x/sweep-y -> {marked: count}`, request `{}`):
     1. `Steps` call the endpoint **with JSON {} — ALWAYS**. The contract's worked-example input
        (the `{"reservations": [...]}` state list) is DOCUMENTATION of DB state — it is NEVER the
        request body. The scenario lives in YOUR PreRequisites seeds.
     2. A sweep is GLOBAL: it touches every eligible row in the DB, so an exact non-zero response
        count WILL be inflated by stray rows other suites left behind — and you CANNOT "flush
        first" inside a test case, because PreRequisites (your seed) always run BEFORE Steps: a
        clearing call would sweep away the very row this case just seeded. Therefore:
        `ExpectedResult` asserts PRESENCE only (`HTTP 200 OK. JSON contains {'marked'`), and the
        PROOF lives in `Post-Assertions` scoped to the ids this case seeded
        (`Execute SQL: SELECT status FROM <table> WHERE id = <dynamic_id> -> Expected: <state>`).
        Asserting an exact **0** is fine (a zero cannot be inflated) — that is how an idempotency
        case shows its second call did nothing. Both rules are machine-checked at save time.
     3. Seeding N rows of the SAME table in one test needs DISTINCT ids — SQL arithmetic is valid:
        `VALUES (<dynamic_id> + 1, ...)`, `(<dynamic_id> + 2, ...)`; the Teardown must then delete
        `id IN (<dynamic_id>, <dynamic_id> + 1, <dynamic_id> + 2)`.
     4. Time-window eligibility boundaries keep the 30s margin rule: "exactly at the boundary" is
        an epsilon trap — seed 30s INSIDE the window when expecting untouched.
   - **TWO CALLS, ONE KEY — COUNT THE WHOLE TABLE BY THE KEY**: when Steps make two or more calls that
     may each write a row under the SAME key (both gateway calls carry `txn-<dynamic_id>`), a count
     narrowed by an outcome (`… WHERE txn_id = 'txn-<dynamic_id>' AND outcome = 'MISMATCH' -> 1`) proves
     one row exists, never what the other call's row says now. Also count the table by the key alone
     (`… WHERE txn_id = 'txn-<dynamic_id>' -> Expected: 2`) and each row the other call should have
     left (`… AND outcome = 'SUCCESS' -> 1`). ONODE-60 TC-022 counted only the MISMATCH row while the
     app rewrote every row of the txn_id. Machine-checked at save time.
   - **CALENDAR-DATE PARAM RULE (report endpoints keyed by date — PLRS-25 playbook)**: an
     endpoint taking a `date` field/query param must NEVER get a hardcoded literal date
     (`'2023-10-01'` etc.) — a test cannot control the wall clock, so the query hits a day with
     zero rows every real run. Use the RELATIVE placeholders that Artemis materializes to
     YYYY-MM-DD at run time: `<today>`, `<today_minus_Nd>`, `<today_plus_Nd>`.
     A MONTH param (`{'month': 'YYYY-MM'}` — PLRS-26 payout) uses `<this_month>` (current month).
     These are the ONLY placeholders Artemis understands — do NOT invent new ones
     (`<today_minus_1m>` etc. reach the API as literal text and 400).
   - ✅ GOOD: `Steps: Call POST /lots/<dynamic_id> + 1/daily-summary with JSON {'date': '<today>'}`
     ✅ ExpectedResult: `HTTP 200 OK. JSON contains {'date': '<today>', 'bookings': 2, ...}`
   - ❌ BAD: `{'date': '2023-10-01'}` in Steps or ExpectedResult (hardcoded).
     Seeds still use NOW() ± INTERVAL as usual so the seeded row falls on <today>.
   - **TIME-WINDOW QUERY PARAM RULE (report endpoints — PLRS-24 playbook)**: an endpoint taking
     `from`/`to` (or similar) datetime QUERY PARAMS must NEVER get absolute datetimes (the
     abs-timestamp gate rejects them — the test runs at an unknowable wall-clock time). Use the
     RELATIVE placeholders, which Artemis materializes to ISO-8601 UTC at run time:
     `<now>`, `<now_minus_Nm>`, `<now_plus_Nm>` (N = minutes).
   - ✅ GOOD: `Call GET /lots/<dynamic_id>/utilization?from=<now_minus_60m>&to=<now>`
   - ❌ BAD: `Call GET /lots/1/utilization?from=2023-10-01T00:00:00Z&to=2023-10-01T01:00:00Z`
     **Seed-inside-window arithmetic:** seed the rows' time columns so the scenario sits STRICTLY
     INSIDE the queried window with margin (≥5 min each side) — e.g. window `[<now_minus_60m>,
     <now>]`, seed session `checkin_at = NOW() - INTERVAL '50 minutes', checkout_at = NOW() -
     INTERVAL '10 minutes'` ⇒ occupied exactly 40 min no matter the seconds that pass between
     seeding and calling. A session that touches the window EDGE (checkin at exactly now-60m)
     makes the count drift with execution delay — epsilon trap, same 30s-margin family.
   - ✅ GOOD: `Mock POST /external/payment/charge to delay response 30000ms (simulate timeout)`
   - ❌ BAD: `Mock POST /external/payment/charge to return HTTP 200 with JSON {'status': 'SUCCESS'...}`
