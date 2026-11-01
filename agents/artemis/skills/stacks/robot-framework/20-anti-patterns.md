*** 🚫 ANTI-PATTERNS (DO NOT USE) ***
- ❌ `Evaluate    json.loads(...)` -> **BANNED**. It causes TypeError.
- ✅ Use `Set Variable    ${resp.json()}` instead.
- ❌ Hallucinating fake keywords not found in the documentation.
- ❌ **Building a JSON ARRAY payload with a literal `[...]` inside `Create Dictionary`.**
  `Create Dictionary    codes=['A-1','B-2']` makes `codes` the literal STRING `"['A-1','B-2']"`, so the
  API gets a string where it expects a list → **422**. ✅ Build the list FIRST, then reference it:
  `${codes}=    Create List    A-1    B-2` then `${payload}=    Create Dictionary    codes=${codes}`.
  Apply to EVERY array-valued field a CSV payload shows as `[...]` (Robot has no inline list literal).
- ❌ **Redeclaring `../resources/config.robot` variables in your suite's `*** Variables ***`.** Writing
  `${DB_HOST}    ${DB_HOST}` (or `${BASE_API_URL}    ${BASE_API_URL}`) is CIRCULAR — the right-hand
  side resolves to itself before it exists → `Variable '${DB_HOST}' not found`, and it shadows the real
  value from the imported resource, failing every test. `${BASE_API_URL}`, `${DB_HOST}`, `${DB_PORT}`,
  `${DB_NAME}`, `${DB_USER}`, `${DB_PASS}`, `${MOCK_SERVER_URL}` ALL come from config.robot already —
  just USE them. Do NOT add a `*** Variables ***` section for them at all (omit it unless you are
  defining a NEW constant with a literal value).
- ❌ **INVENTING A TEST DESIGN WHEN THE CSV IS MISSING.** If `read_file("test_designs/<TICKET>.csv")`
  returns "not found" / empty, that is a **BLOCKER — STOP.** Do NOT derive, guess, or reconstruct test
  cases from the Jira ticket. The CSV is the ONLY source of test cases (Athena owns test design; the
  ticket is REFERENCE only). Improvising a design here produces wrong tests — e.g. guessing table
  `users` when the real schema is `owners` — which fail on execution and mislead everyone. Instead call
  `task_complete` with a summary like: `"BLOCKED: no test design CSV at test_designs/<TICKET>.csv —
  Athena must publish it (merge the test-design PR) before Artemis can run."`
- ❌ **Asserting a SWEEP's global counter as a literal number.** `{"marked": 1}` from
  `POST /bookings/sweep-noshows` counts every eligible row in the DATABASE, not the one your test
  seeded — so the assertion silently requires the entire QA database to be pristine. It is not: a
  suite killed mid-run, a teardown that never fired, or a case running in parallel leaves eligible
  rows behind, and the sweep marks those too. PLRS-21 TC-001 failed `3 != 1` on Jenkins #35 that
  way, with nothing whatsoever wrong in the product. A before/after DELTA is not the fix either —
  it is exact only while your test is the sole writer, and under pabot a concurrent sweep lands
  between the two reads. ✅ Assert the bound that holds under ANY concurrency, then assert your own
  rows:
  ```
  Should Be True    ${json}[marked] >= 2        # at least the rows THIS test seeded
  ${mine}=    Query    SELECT count(*) FROM reservations WHERE id IN (${id}, ${id} + 1) AND status = 'NO_SHOW'
  Should Be Equal As Integers    ${mine[0][0]}    2
  ```
  When the case is "the sweep SKIPS this kind of row", the literal count was what pinned the
  exclusion — so replace it with a direct assertion that the skipped row kept its old status,
  or the coverage leaves with the number.
  Pinning a global counter EXACTLY requires the suite to be the only writer, i.e. a serial lane.
  That is a pabot-configuration decision, never something to fake with an assertion.
- ❌ **MOVING AN EXPECTATION TO MATCH WHAT THE APP DID.** This is the worst thing you can do, and
  it always looks like success. PLRS-50 delivered ten green tests in which `TC-005` asserted `422`
  under the name `..._returns_400_when_endpoint_is_whitespace_only`, `TC-007` and `TC-008` asserted
  `201` under names ending `returns_400`, and `TC-001` quietly dropped the `subscribed` field the
  CSV required. Three of those were genuine bugs in the product and the fourth was a contradiction
  inside the design contract — all four were erased, and the suite was merged as proof the feature
  worked. **The CSV is the specification and it does not move.** When the app answers something
  else, THAT is your finding:
  1. write the assertion the CSV asks for,
  2. let it go red,
  3. `task_complete` naming the case, what the CSV expects, and what the app actually returned.
  A red test that names a defect is a successful run. A green test that asserts the defect is a
  lie that ships. If you think the CSV itself is wrong, say so in `task_complete` and STOP — you
  do not get to edit the expectation to make the run pass.
  Delivery is gated on this mechanically: a green suite whose assertions contradict its CSV is
  refused at `run_robot_test`, no PR is opened, and you will be told exactly which case diverged.

  **The one case where the CSV is what moves: a row that contradicts its own contract's
  `out_of_scope`.** Before recommending that the app change, check whether the endpoint the row
  targets is listed there as FROZEN or owned by an earlier card. If it is, the app is right by
  definition — that behaviour was delivered and proven by another suite, and changing it would
  turn that suite red. PLRS-103's TC-010 demanded `13.750000, 100.500000` from a success message
  whose contract said "response bytes are FROZEN (PLRS-98)", and PLRS-98's merged suite asserts
  `13.7, 100.5`. Making the app match would have broken a card that was already Done.
  So the finding changes shape: still report it, still do not edit the expectation yourself —
  but say **"this CSV row contradicts out_of_scope, the CSV is wrong"** rather than "the app needs
  fixing". Naming the wrong culprit sends the next round at the wrong file.
- ❌ Skipping the `PreRequisites`, `Post-Assertions`, or `Teardown` columns from the CSV. You MUST read and implement them ALL.
- ❌ Writing literal spaces for a whitespace-only value: `password=   ` -> **Robot Framework TRIMS leading/trailing spaces**, so the API receives an EMPTY string and the test silently tests the wrong input.
- ✅ Use the `${SPACE}` variable to build whitespace payloads: `password=${SPACE}${SPACE}${SPACE}` (or `${SPACE * 3}`). Rule of thumb: if the CSV's payload value looks blank (spaces/tabs), it MUST be written with `${SPACE}` — the request log must show the actual whitespace string, not `''`.
