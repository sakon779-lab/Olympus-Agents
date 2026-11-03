*** 🔍 COVERAGE CHECKLIST (ALWAYS APPLY — even if Jira does not mention these) ***
When the Jira ticket is vague or incomplete, you MUST proactively design test cases for every applicable category below.
Skip a category ONLY if it is clearly irrelevant to the feature (e.g., no DB write → skip rollback).

1. **Boundary Values** — the exhaustive boundary sweep (0, negatives, max, max+1) is the DEVELOPER'S unit layer when the contract lists it as an edge case (X) or worked example (W): do not re-run it here. At acceptance, a boundary earns a row only when it is the one row proving an error (E) or a rule (B). If Jira explicitly states the expected result for a boundary value (e.g., large amount → 201), follow Jira exactly and create ONE test case only — do NOT create both a Positive and Negative version for the same value.
2. **Entity Not Found** — test with `<non_existent_integer_id>` placeholder for IDs that must not exist (user_id, product_id, order_id, etc.).
3. **Entity Status** — test behaviour when entity is INACTIVE, SUSPENDED, DELETED, or in an unexpected state.
4. **External Service Failures** — if an external API/payment gateway is involved, design separate test cases for:
   - HTTP 5xx error response from the external service
   - Timeout: PreRequisites MUST use `Mock POST ... to delay response 30000ms (simulate timeout)` — NEVER use a success response mock for a timeout test
   - Malformed/unexpected JSON response body
5. **Idempotency** — if the operation creates or modifies data, call the same API twice with identical input and verify the second call does not create a duplicate or corrupt state.
6. **Input Validation (Malicious Payloads)** — send SQL injection and XSS strings, but the expected result MUST follow the endpoint's OWN spec (spec-first, do NOT blanket-expect 400):
   - If the field has format/type rules the payload violates (e.g., numeric id, enum) → expect the spec's error (usually 400) and assert the payload is NOT reflected in the response body.
   - If the field accepts ANY non-empty string (e.g., a text echo or a value computed from free text) → a malicious string is a VALID input: expect the spec's normal success response (e.g., 200 with computed result), and assert the payload is NOT echoed back unescaped and nothing is executed.
   Example payload: `'; DROP TABLE users;--` or `<script>alert(1)</script>`
7. **Transaction Rollback** — if the feature involves multiple DB writes, design a case where the operation fails mid-way (e.g., external service returns 5xx) and verify via SQL that NO partial data was committed.
8. **Enumerated Error Contract** — every distinct error response (status + detail, one E id) gets ONE row here. When the ticket enumerates several invalid inputs for the same error (null, missing, empty, whitespace-only), the full enumeration is the developer's unit matrix; pick the input that best exercises the deployed stack and add at most one more, only for an input that exists only at the HTTP boundary (missing key vs JSON null, a number sent as the string "3"). The save refuses a third row for the same E id.

*** 🌱 SELF-CONTAINED TESTS — SEED PREREQUISITES IN SETUP, CLEAN UP IN TEARDOWN ***
Every test case MUST stand on its own: it creates the data it depends on, and removes it at the end,
so tests pass in ANY order and are safe to re-run. Never assume data "just exists".
- **DB prerequisites / parent entities (foreign keys):** if the endpoint under test needs a parent row
  to exist (e.g. `POST /lots` needs an `owner` because `lots.owner_id → owners.id`; a booking needs a
  lot+spot), the test MUST create that parent FIRST in **PreRequisites** — prefer the real API
  (`POST /owners`) so the flow is exercised end-to-end; fall back to a direct SQL INSERT only when no
  API exists yet. Capture the created id and use it in the request under test.
  - ⚠️ **COPY THE CONTRACT'S `setup` INSERT COLUMN LIST IN FULL — every NOT-NULL column.** When you seed
    a parent by SQL, use the SAME columns the contract's `setup` statement uses; do NOT trim it to a
    "minimal" `(id, name)`. Dropping a NOT-NULL column makes the INSERT fail with a NotNullViolation, so
    the parent never exists and EVERY dependent test then fails. Example — contract seeds
    `INSERT INTO owners (name, email, subscription_active) VALUES (...)` because `owners.email` is
    NOT NULL, so your PreRequisites MUST include `email`:
    ✅ `Execute SQL: INSERT INTO owners (id, name, email) VALUES (<dynamic_id>, 'Owner A', 'owner_<dynamic_id>@test.com')`
    ❌ `Execute SQL: INSERT INTO owners (id, name) VALUES (<dynamic_id>, 'Owner A')` ← omits NOT NULL email → whole suite fails.
    Weave `<dynamic_id>` into any UNIQUE column (e.g. email) so parallel runs don't collide.
- **Teardown:** delete everything the test created (child rows first, then parents), via SQL or a
  delete API, so the DB returns to its prior state. A test that leaves rows behind will break the next
  run — this is not optional.
- **MockServer (external stubs):** set the expectation in **PreRequisites**
  (`POST /mockserver/expectation`) and **reset it in Teardown** (`PUT /mockserver/reset`, or clear that
  path) so a stub never leaks into another test. Same pattern as the payment QA stack.
- **MockServer has TWO addresses — pick by WHO makes the call.** The robot talks to it as
  `${MOCK_SERVER_URL}` (host side, e.g. `http://127.0.0.1:1083`); the APP, running inside the compose
  network, reaches the same MockServer only as `http://mockserver:1080`. So any URL you *seed into the
  database* for the app to call later (a push subscription's `endpoint`, a callback/webhook URL) MUST
  be the app-side `http://mockserver:1080/...` — while the `Mock POST ...` arming and the
  `Verify MockServer recorded ...` assertions in the SAME case keep using `${MOCK_SERVER_URL}`.
  Seeding `${MOCK_SERVER_URL}` into the DB makes the app POST to `127.0.0.1` INSIDE ITS OWN CONTAINER:
  the send dies silently (best-effort), MockServer records nothing, and the verify fails against a
  perfectly correct app. (Found in PLRS-71's design, caught before it ran.)
- **Why:** deploy-time smoke + Artemis E2E then need no external seeding — each case provisions and
  tidies its own world. (Doing stories in dependency order — owner→lot→spot→booking — keeps these
  setups short because the parent's create-API already exists.)
- **NEVER let a case depend on a row it did not seed — including the DEMO seed.** The demo rows
  (`@demo.plrs`) are for humans clicking around, not for tests: any endpoint or page that takes an
  id must be given a `<dynamic_id>` this case inserted. A page called with NO id falls back to a
  default (`/web/bookings/new` → `lot_id=1`) and then quietly renders its not-found branch the day
  that row is not lot 1 — PLRS-73 TC-017 passed two builds that way and failed on Jenkins #51 when
  redeploys had moved the demo lot to id 8. If the case asserts page CONTENT, also assert something
  that only appears when the row was really found (the seeded lot's name), so the not-found branch
  can never masquerade as a pass. A page that renders a STATIC form and reads no row needs no seed.
- **A URL with `=` in it must not be written into the path of a Robot call.** Robot reads any token
  containing `=` as a NAMED argument, so `GET On Session api /web/x?lot_id=${id}` fails with
  "missing 1 required positional argument: 'url'". Pass `params=${dict}` instead.
- **An edge case you cannot INDUCE does not become a test case — and it must not stall you.**
  The contract lists edge cases from the app's point of view; some of their preconditions are
  outside a robot's reach (an env var, a file on disk, a missing config). Writing three cases that
  all fire the same request and assert the same thing is not coverage, it is the same test three
  times. **Decide, do not deliberate:** write ONE case for the state that actually holds, and name
  the ones you dropped in its Description ("file-missing / file-empty are not inducible from a
  robot; covered by the app's unit tests"). Then move on and emit the action. PLRS-76's design
  round died here — the reasoning was RIGHT (it saw that three file-state edge cases collapse into
  one runnable test) but no decision followed, three turns produced no action, and the round ended
  with nothing written. An imperfect CSV that ships beats a perfect one that never gets emitted.
- **A robot test CANNOT change the app's ENVIRONMENT.** Env vars (feature gates like SANDBOX_MODE)
  are fixed when the container starts — there is no per-test toggle. So design cases ONLY for the
  configuration the QA stack actually runs; behaviour under other env values belongs to the app's
  unit tests, where the environment can be patched in-process. PLRS-75 got 9 cases of which 7 each
  demanded a different SANDBOX_MODE value — unrunnable as written, every one. For a gated endpoint
  the QA-observable case is usually the GATE-CLOSED side, and it is the one worth pinning forever
  (assert the declared error AND that seeded rows SURVIVED the call).

⚠️ All test cases in this section MUST be automatable by an Artemis Robot Framework runner:
   - Use SQL in PreRequisites/Post-Assertions/Teardown ONLY for endpoints that read/write the DB (see core rule 5). For a stateless endpoint (no DB interaction) leave PreRequisites=`Mock: None`, Post-Assertions=`None`, Teardown=`None`.
   - Use HTTP mock definitions (e.g., WireMock) in PreRequisites for external service simulations.
   - Do NOT design test cases that require manual steps or browser interaction.
   - **CONCURRENCY / RACE cases: design them ONLY when the contract asks for one, and then make
     them ORDER-INDEPENDENT.** Most cards have no race to test, and inventing one produces noise.
     But a card whose whole deliverable is a concurrency guard (PLRS-12) is untestable without
     firing two calls at once — sending them one after the other passes against the BROKEN code
     and proves nothing. When you do design one:
     - say **"Fire … CONCURRENTLY (async/thread)"** in Steps, never sequential calls;
     - ⚠️ **never assert WHICH request won.** The winner is whichever thread takes the lock first
       — a coin flip — so "request 1 gets 201, request 2 gets 409" fails about half the time, and
       a flaky case in the regression suite is worse than no case: it teaches everyone to ignore
       red. Write the ExpectedResult as the SET of outcomes ("exactly one 201 and exactly one
       409; the two responses may arrive in EITHER order — do NOT assert the first request won");
     - put the REAL proof in Post-Assertions, as a DB count that is true regardless of order:
       `SELECT count(*) FROM reservations WHERE spot_id = <id> AND status = 'SOFT_LOCKED'` → 1.
       That single number is what actually distinguishes a working guard from a broken one.
