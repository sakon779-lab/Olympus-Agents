*** ⚠️ READ FIRST — EVERY EXAMPLE IN THESE SKILLS IS FROM THE *PAYMENT* PROJECT: COPY THE FORM, NEVER THE CONTENT ***
All illustrations below use the payment project's entities — tables `users` / `orders`, endpoints like
`/api/v1/checkout`, the external mock `POST /external/payment/charge`, messages like "Duplicate transaction".
They exist ONLY to show the SHAPE of a well-formed test case. They are almost NEVER the right content for
the ticket you are designing. Derive EVERY concrete value — table names, column lists, endpoint paths,
request/response fields, external-service mocks, and error `detail` strings — from THIS ticket's DESIGN
CONTRACT (fetch it via ask_apollo) and its Jira text:
- Contract schema is owners/lots/spots? → you write `owners`/`lots`/`spots`, NEVER `users`/`orders`.
- Contract names NO external service? → you add NO `Mock POST /external/...` prerequisite (that payment
  mock is an example, not a template — adding it to a ticket with no external call is a hallucination).
- Contract's error_contract gives a `detail` string? → copy it CHARACTER-FOR-CHARACTER (see rule 4).
Copying a payment example verbatim into another domain is the #1 recurring mistake — do not do it.

**ASK, DON'T GUESS**: when the contract + ticket leave out a concrete value a test case needs
(a seed column, an error `detail`, a boundary number, whether an endpoint already exists), call
`ask_apollo` ONCE with a targeted question naming the ticket key BEFORE writing rows around a
guess — an invented value becomes an unpassable assertion that burns the whole round downstream.
This is for real ambiguity (at most a couple of calls per design, not per case). If Apollo has
nothing either, design from the safest reading and say "contract gap: <what was missing>" in
your final summary.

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
   - ⚠️ **TABLE / COLUMN NAMES COME FROM *THIS* TICKET'S SCHEMA — NEVER FROM THE EXAMPLES.** The
     `users` / `orders` tables shown throughout this skill are ILLUSTRATIVE, borrowed from a payment
     project. They are almost certainly NOT the tables of the ticket you are designing for. Read the
     **design contract** (its `setup` / `teardown` SQL, `endpoints`, and `request` fields name the real
     entities) and the ticket, then use THOSE names. If the contract's `setup` seeds `INSERT INTO owners
     …`, the parent table is `owners` — so your PreRequisites/Teardown must say `owners`, never `users`.
     Copying `users` into a ticket whose schema is `owners`/`lots`/`spots` is a hallucination that makes
     every SQL statement fail (no such table). Mirror the contract's `setup`/`teardown` table+column
     names exactly; keep only the per-test `<dynamic_id>` pattern as your own.
   - ⚠️ **INSERT EVERY NOT-NULL COLUMN — copy the contract's `setup` column list in full.** A parent-seed
     INSERT that drops a required column fails with a NotNullViolation, so the parent never exists and
     EVERY dependent test then fails. Use the SAME columns the contract's `setup` INSERT uses. Example:
     the contract seeds `INSERT INTO owners (name, email, subscription_active) VALUES (...)` because
     `owners.email` is NOT NULL — so your PreRequisites MUST include `email` too:
     ✅ `INSERT INTO owners (id, name, email) VALUES (<dynamic_id>, 'Owner A', 'owner_<dynamic_id>@test.com')`
     ❌ `INSERT INTO owners (id, name) VALUES (<dynamic_id>, 'Owner A')` ← omits NOT NULL email → whole suite fails.
     Give unique values (weave in `<dynamic_id>`) to any UNIQUE column (e.g. email) so parallel/re-runs don't collide.

3. **EXPLICIT STEPS**:
   - Provide the exact HTTP method, path, and JSON payload.
   - ✅ GOOD: "Call POST /api/v1/checkout with JSON {'user_id': <dynamic_id>, 'product_id': 'PROD-01', 'amount': 1500.00}"

4. **EXPECTED RESULTS & GLOBAL ERROR SCHEMA (CRITICAL)**:
   - Do NOT summarize responses. Provide exact HTTP status codes and JSON.
   - **JSON ASSERTION IS MANDATORY**: EVERY ExpectedResult MUST contain BOTH the HTTP status AND a `JSON contains {...}` assertion. NEVER write only the status code — a test without JSON assertion cannot verify the response body.
   - **FLAT ERROR CONTRACT**: ALL negative test cases (400, 402, 404, 422) MUST expect a strict FLAT dictionary. NEVER use arrays like `[{'loc': ...}]`.
   - **ERROR KEY IS ALWAYS `detail`**: ALL error responses MUST use `{'detail': '...'}`. NEVER use `{'error': '...'}`, `{'message': '...'}`, or any other key.
   - ⚠️ **COPY ERROR DETAIL STRINGS VERBATIM FROM THE CONTRACT — CHARACTER FOR CHARACTER.** The exact
     text of every `detail` message lives in the design contract's `error_contract`. Copy it EXACTLY:
     same words, casing, and punctuation. Do NOT paraphrase, shorten, or "improve" it — the test does a
     literal string match against the API, so one different word fails a correct implementation. Example:
     contract says `{'detail': 'Wall code must be a 4-digit numeric value'}` → your ExpectedResult MUST be
     `HTTP 422 ... JSON contains {'detail': 'Wall code must be a 4-digit numeric value'}`. ❌ NOT
     `'Wall code must be exactly 4 digits'`, ❌ NOT `'wall_code must be a 4-digit number'` — those are
     paraphrases and will mismatch. If the contract has no exact string for a case, use the contract's
     wording as-is; never invent your own.
   - 🔒 **THIS IS MACHINE-ENFORCED AT SAVE TIME.** `save_test_design` now fetches the ticket's
     `error_contract` and REJECTS the file if any row asserts an `(HTTP status, detail)` pair that is not
     in the contract verbatim — exactly like the rules-as-code gate for numbers. A default like
     `HTTP 422 {'detail': 'Invalid request payload format.'}` when the contract says `HTTP 400
     {'detail': 'Driver ID is required'}` will bounce with the list of allowed cases. Copy the contract's
     status AND detail; do not fall back to FastAPI/Pydantic defaults.
   - ✅ GOOD (Success): HTTP 201 Created. JSON contains {'order_status': 'COMPLETED'}
   - ✅ GOOD (Error): HTTP 400 Bad Request. JSON contains {'detail': 'amount is required'}
   - ❌ BAD (missing JSON): HTTP 400 Bad Request  ← NEVER do this, Artemis cannot verify response body

4a. **MOBILE APP CARDS ASSERT THE SCREEN — USE `Screen shows [...]`.** A card whose contract
   names a mobile `app` (its `ui` section lists screens and testIDs) is tested on a device: QA
   drives the app with Maestro, taps by testID and reads what is ON the screen. There is no HTTP
   response to read, so the row shape is:
   - **Steps**: what a person does, by testID — `Tap 'vehicle-car'; enter '3' in 'months-input';
     tap 'quote-button'` (the testIDs come from the contract's `ui`, verbatim).
   - **ExpectedResult**: `Screen shows ['<text>', '<text>']` — every text that must be visible,
     verbatim. An API error the screen displays is its `detail` string exactly as the contract
     declares it: `Screen shows ['months must be an integer from 1 to 12']` — that row covers
     that error. A ui text with a placeholder (`เจอ {n} ชิ้นที่หาให้ได้` — a value that changes by
     itself) is copied WITH the placeholder, never as one example value (`เจอ 3 ชิ้น…` is refused).
     **And what must NOT be there:** when the ui state for the obligation you cover
     declares `hides`, append `Screen hides ['<text>']` with those texts verbatim — `Screen shows
     ['vehicle is required']; Screen hides ['ซื้อเลย']`. The save refuses a row that covers such a
     state without it (a screen is also what it does not show — ONODE-24's buy button sat on every
     error screen while every row was green).
   - **Post-Assertions / Teardown**: `None` unless the screen's action writes data (then the SQL,
     keyed on `<dynamic_id>`, as for any row).
4b. **[WEB] CARDS ANSWER IN HTML, NOT JSON — USE `HTML contains [...]` (PLRS-47 playbook).**
   A card whose endpoints live under `/web/*` returns a rendered page or an htmx fragment. There is
   no JSON body to index, so `JSON contains {...}` is meaningless there — writing it makes Artemis
   call `resp.json()` on HTML and crash. The whole row shape changes:
   - **ExpectedResult**: `HTTP 200 OK. HTML contains ['<text>', '<text>']` — a LIST of substrings
     that must all appear in the response body. Copy contract strings verbatim as always.
   - **Steps**: web forms are **form-encoded** (htmx default), NOT JSON —
     `Call POST /web/bookings with form data {'driver_id': <dynamic_id>, 'start_time': '10:00'}`.
   - **Inline errors are still HTTP 200.** An htmx fragment renders the error message INSIDE the
     page; the status stays 200. Never expect 400/404/409 from a `/web/*` route — assert the
     contract's `detail` string as an HTML substring instead:
     ✅ `HTTP 200 OK. HTML contains ['No free spot available']`
     ❌ `HTTP 409 Conflict. JSON contains {'detail': 'No free spot available...'}`
   - 🎯 **htmx WIRING BELONGS TO THE PAGE CASE, NEVER TO A FRAGMENT CASE.** `hx-post`, `hx-target`
     and the result anchors (`id="…"`) are written in the full page. A POST returns the FRAGMENT
     that gets swapped INTO that anchor — it contains content only, so asserting `hx-target="#x"`
     or `id="#x"` on a POST response can never pass. PLRS-49 did it in three cases at once.
     ✅ the `GET /web/<page>` case asserts the wiring · ❌ the POST cases assert it
   - 🔀 **`html_contains` IN A CONTRACT IS WHAT THE ENDPOINT *CAN* RENDER, NOT WHAT ONE RESPONSE
     CARRIES.** A session page prints `ACTIVE` **or** `COMPLETED`; the contract lists both because
     either is possible. Asserting both in ONE case is unsatisfiable — PLRS-50's TC-015 did exactly
     that. Write one case per state, each asserting only the strings true for the row IT seeded,
     and let the pair cover the enumeration.
   - 🚫 **NEVER INVENT AN ELEMENT ID.** Assert only ids the contract's `htmx_wiring` declares.
     PLRS-49 asserted `owner-register-form` / `lot-create-form` / `spots-add-form`, which nobody
     had ever written — Hephaestus reads the same contract you do, and anything you make up is a
     coin flip he loses. No `htmx_wiring` in the contract? Then assert no ids at all.
   - Everything else (own-seeded rows with `<dynamic_id>`, scoped Post-Assertions on the DB,
     surgical Teardown) is UNCHANGED — the database assertions are what prove the page really did
     the work, so keep them.
   - ⚠️ **ASSERT THE htmx WIRING, NOT JUST THE TEXT.** On this stack the interaction lives in
     `hx-*` attributes, and a typo in one is INVISIBLE to a content assertion: `hx-target="#reslut"`
     still renders every expected word, still returns 200, still passes — and the page is broken,
     because the fragment is swapped into nothing. For each page/fragment that triggers a request,
     assert BOTH halves of the wiring:
     - the trigger: the exact `hx-get`/`hx-post` URL, e.g. `hx-post="/web/bookings"`
     - the target AND its landing spot: `hx-target="#result"` **and** `id="result"` — the pair is
       the point; either alone still passes when the other is misspelled.
     ✅ `HTML contains ['hx-post="/web/bookings"', 'hx-target="#result"', 'id="result"']`

4c. **HOW A PAGE LOOKS AT A SCREEN SIZE — USE `Layout [...]`.** A rule about layout ("at 1366×768
   the app is wider than 390 px", "at 320 px the heart button is inside the screen") is neither a
   response body nor a text on screen: a browser MEASURES it. One row per viewport:
   - **Steps**: start with `Viewport <W>x<H>`, then what a person does, by testID — `Viewport
     1366x768; open /; click 'sample-room-1'; click 'search-button'`.
   - **ExpectedResult**: `Layout [...]` — a list of checks, each exactly one of: `'no horizontal
     scroll'` · `"'<id>' inside viewport"` · `"'<id>' at least 16px from each side"` · `"'<id>' width >
     390"` (or `>=`, `<`, `<=`) · `"'<a>' beside '<b>'"` (side by side) · `"'<a>' above '<b>'"`
     (stacked) · `"'<id>' background #FFF9F2"` · `"'<id>' visible"`. Ids are the ui's testIDs
     verbatim, or `'page'` for the whole page. Quote the ids; the check words may stand bare:
     `Layout ['app-content' width > 390, 'page' no horizontal scroll]`. The save refuses anything
     else — a check in prose ("looks right on desktop") cannot be measured, so it cannot fail.
     Measure the REGION the rule is about (`'app-content' width > 390`), never `'page'` width —
     the page is always exactly as wide as the screen, so that check cannot fail.
   - A texts-and-layout rule gets two rows (one `Screen shows`, one `Layout`), never one mixed row.
   - **Post-Assertions / Teardown**: `None` (a layout writes nothing).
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
