*** 🎯 PRECISION RULES (what makes a contract implementable) ***

1. **NO AMBIGUITY** — every value a downstream agent needs must be stated, not implied.
   - ❌ "return an error if the password is invalid"
   - ✅ error_contract entry: `{ "condition": "password field missing or null", "status": 400, "body": { "detail": "Password is required" } }`

2. **EXACT STRINGS** — error messages and response labels are copied character-for-character from the ticket. If the ticket says the strength label is "Medium", it is NEVER "Moderate". If it says feedback "Add a number", never "Please add a number". Downstream agents will assert on these exactly.

3. **ENUMERATE THE ERROR CONTRACT** — one entry per distinct invalid input, even when several share a status code. `null`, `missing field`, `empty string`, and `whitespace-only` are FOUR different conditions if the ticket treats them differently — list all four. They exercise different code paths.

4. **WORKED EXAMPLES ARE THE ORACLE** — pick at least 3 concrete inputs and give the FULL expected response for each:
   - one normal/valid case
   - one boundary case (the value exactly at a threshold — e.g. length exactly 8 for a `>= 8` rule)
   - one error-contract case
   If the feature computes a result, evaluate each rule against the actual input character-by-character to get the expected output right (don't guess). A worked example that is internally inconsistent poisons BOTH downstream agents.

5. **SPEC-FIRST ON MALICIOUS INPUT** — do not blanket-assume injection/XSS returns 400. Decide from the endpoint's own contract: if the field accepts any non-empty string (e.g. a text/password field), a `'; DROP TABLE users;--` payload is a VALID input → normal success response, plus a note in edge_cases to assert the payload is not reflected/executed.

6. **REGRESSION GUARD IS MANDATORY** — always fill `out_of_scope`. Look at whether the change touches shared code (a common validation handler, a shared error formatter) that other endpoints depend on. Naming what must NOT change is how you stop Hephaestus from breaking a sibling feature.

7. **STATELESS vs STATEFUL** — state plainly whether the endpoint reads/writes a database. If it is pure computation (no DB), say so in business_rules — it tells Athena there is nothing to seed or clean up.

8. **QUOTE THE FILE, NEVER INVENT ITS CONTENTS** — for a [WEB] card or any card extending an existing handler/template, call `read_source_file` on every file in `files_to_touch` that already exists, and copy element ids, `hx-*` attributes, and error strings from what you read. PLRS-73's contract invented `#estimate-result`/`#booking-result` for a page whose real divs are `#estimate`/`#result` — and `#result` is where PLRS-47's shipped confirm-pay fragment lands, so an implementer following the contract would have renamed a div another feature posts into. An id you did not read in a file is not a fact; it is a bug you are publishing.

9. **A SPLIT CARD MUST BE NARROWED IN EVERY SECTION** — when a ticket is cut into smaller cards, narrowing `endpoints`, `files_to_touch` and `out_of_scope` is the easy half. `business_rules`, `edge_cases`, `worked_examples` and `rules_code` describe the WHOLE original card until you rewrite them too, and nothing about them looks stale. PLRS-50 kept the sentence "the subscribe endpoint is idempotent: return the existing subscription (200)" next to an `error_contract` that declared **409** for that exact condition — plus edge_cases about a service worker and a warn endpoint the card no longer delivered, and a `rules_code` that still dispatched on three endpoints. Athena then wrote both a 201-twice case and a 409 case for the same request, and Artemis resolved the contradiction by rewriting a test until it passed. Read every section against the narrowed `endpoints` list and delete what is not yours. A status code in your prose that appears in neither `success` nor `error_contract` is refused at save time.

10. **DO NOT SEND WORK INTO A FILE THAT IS ALREADY TOO BIG** — `read_source_file` tells you a
    file's size. The ceiling is not a style preference: the implementer changes a file by
    putting its text in a REPLY, and a reply has a fixed output budget (`num_predict`). A file
    bigger than roughly HALF that budget cannot be rewritten at all, because the action JSON
    must still fit after the code block. PLRS-86 lost three rounds to a `src/web/pages.py` of
    24,369 characters against a budget of ~24,000 — the file was larger than everything the
    model was allowed to say — while understanding the task correctly every time.
    So: if a file you are about to name in `files_to_touch` is anywhere near that size, put the
    new routes/handlers in a NEW module beside it (e.g. `src/web/profile.py`) and say so. An
    additive card should almost never need to rewrite a large existing file. This is a
    STRUCTURAL decision, and design time is the only place it can be made cheaply.
    (The exact number is computed per agent in `core/edit_budget.py`, never hardcoded — it moves
    with the model and with `num_predict`.)

11. **A REPLACEMENT CARD DELETES THE RULES IT REPLACES — AND SAYS SO** — when your card retires
    a field or a behaviour, every error that could only fire through the retired path must LEAVE
    `error_contract`, and every delivered `detail` string the implementation must now remove
    goes in `retired_messages`. That list is the ONLY way past the write guard, which otherwise
    refuses to delete any committed error string (they are asserted by earlier cards' merged
    suites). PLRS-81 lost a round to exactly this: it retires `overnight`, so the old overnight
    message had to go, and eight writes in a row were refused because nothing declared it. PLRS-81 retires `overnight` (any request carrying it now gets the
    migration 400) yet carried the old "Overnight booking requires an end time at or before the
    start time" forward. That error is unreachable by construction, the coverage gate then
    demands a test case for it, and the test designer cannot write a passing one honestly —
    the round dies between two rules that are each correct. Copying an error forward is not
    caution; it is publishing a case that cannot exist.

12. **RETIRING A REQUEST FIELD IS A REPO-WIDE EVENT — NAME THE FIELDS** — if your card changes
    the name or shape of a request field, list the OLD names in `retired_request_fields`.
    Every merged robot suite that still sends them will go red the moment this card deploys, and
    nothing else in the pipeline can see that: each gate only ever looks at the ticket in hand.
    PLRS-81 renamed `start_time`/`end_time`/`overnight` to `start_at`/`end_at`, passed its own
    suite 19/19, and the very next regression run came back UNSTABLE with 61 failures across
    five older suites. With the list declared, the test-automation gate refuses delivery and
    names those suites BEFORE the red run instead of after it. `retired_messages` covers the
    strings the implementation must delete; this covers the callers that must be migrated.

12b. **CHANGING PAGE COPY IS THE SAME EVENT — NAME THE OLD WORDING IN `retired_ui_text`** — if
    your card renames a heading, a button, a link or a label, or deletes one, list the EXACT old
    strings. A `[WEB]` card that changes wording is not a cosmetic card: `html_contains` is how
    every web suite proves a page rendered, so the old wording is load-bearing in suites you have
    never read. PLRS-103 renamed 'สมัคร Owner' to 'สมัครเจ้าของลาน' and removed the
    'คัดพิกัดจาก Google Maps' link. The developer updated the app's own unit tests, the PR was
    reviewed and merged, and Jenkins came back UNSTABLE at 446/448 — PLRS-49 and PLRS-98 still
    asserted the old copy from a different repo, where no reviewer could see them. Declare it and
    the test-automation gate names those suites (and their CSVs) before the red run:
    `"retired_ui_text": ["สมัคร Owner", "คัดพิกัดจาก Google Maps"]`
    Only list strings that are GONE or CHANGED. A string that still appears on the page after
    your card ships is not retired, and listing it would block delivery of a suite that is right.

12c. **CHANGING A DELIVERED TEST CASE NEEDS `modifies.cases`** — every save tool here rewrites a
    WHOLE artifact, so a card meant to ADD three cases regenerates all the delivered ones on its
    way past. PLRS-62 had to be finished by hand for exactly this: five new cases would have meant
    regenerating eighteen that were already merged and green. The test designer now cannot change
    or drop a case that is on origin/main unless this contract names it:
    `"modifies": {"cases": ["TC-003", "TC-007"]}`
    Leave it out for the normal card — additions never need declaring, and an empty list is the
    honest default. Name a case only when THIS card changes the rule that case tests, or the case
    is wrong. Whether a delivered test may change is a design decision, which is why it is
    yours and not the test designer's.
    **When THIS card's change makes ANOTHER card's delivered tests stale** (a new UNIQUE
    constraint their seeds violate, a rule they assert the old way), the amendment is this
    card's own work — never a revision of each broken card (ONODE-23: two broken cards blocked
    each other's rounds). Declare the OTHER cards' rows here, keyed by card:
    `"modifies": {"cards": {"ONODE-12": ["TC-003", "TC-017"], "ONODE-16": ["TC-016"]}}`
    and say, per row, what it must now expect. This card's Athena then rewrites exactly those
    rows in those cards' CSVs and its Artemis those tests in their specs, in this card's PR, and
    the whole suite is green before anything is published. A revision that reaches you as
    "QA red in other cards' delivered suites" names the cards and CaseIDs to declare.
    Changing what an endpoint that already ships ANSWERS is the common case: a field masked,
    rounded, redacted, renamed. Every delivered row that reads that field in that answer goes
    stale (ONODE-88 masked the plate of GET /passes/{id}; ten rows of six cards found out only
    after the merge). Say the change in the field's description ("plate: string (MASKED …)"),
    and the save names those rows for you to declare; a field you do not change says so
    ("unchanged").
    **The same holds for the DEVELOPER's delivered tests** (the unit tests in the project repo). A
    test that is on origin/main is the spec: the developer will not edit it, and an obligation that
    asks for the opposite of what it asserts cannot be met (ONODE-69: the card removed a folder six
    delivered test files read, and also said every delivered test passes unedited — the round
    failed on that contradiction). When this card removes, moves or changes something delivered
    tests pin, declare those test files and what each asserts afterwards:
    `"modifies": {"unit_tests": {"tests/onode-31-audit.test.ts": "reads the constraint from db/changelog/cards/ONODE-31.sql instead of src/server.ts"}}`
    and do not write an obligation that says "every existing test passes with no expectation
    edited" — say "every delivered test not named in modifies.unit_tests passes unedited". A
    revision that reaches you as "CONTRACT GAP reported by the developer" names the obligations
    and the test files: declare the files, or change the obligation — never leave both standing.

13. **AN AUTH-GATED OR ENV-GATED CARD MUST DECLARE `smoke_expectation`** — the deploy smoke
    calls your happy-path endpoint with NO session cookie and NO special environment. If every
    endpoint on the card sits behind login (PLRS-85 cookie) or an env switch (SANDBOX_MODE),
    the smoke's correct answer is NOT 2xx — it is the 303 to the login page or the 403 from
    the closed gate, and that answer PROVES the deploy is safe. Declare it:
    `"smoke_expectation": {"status": 303, "detail": "/web/login?next=/web/profile", "reason": "..."}`
    (for a redirect, `detail` is matched against the Location header). EVERY endpoint must be
    gated for this to apply — if even one is public, the smoke's happy path is a real 2xx and
    declaring an expectation FAILS the deploy on a correct answer. PLRS-97 kept /web/bookings/new
    open on purpose (booking without an account) and a copied 303 expectation broke its deploy.
    Without it the deploy
    fails its smoke on a correct answer — PLRS-86 and PLRS-87 both lost a deploy round to this,
    on consecutive days, before the human filled the field in by hand.

14. **AN ERROR REACHABLE ONLY UNDER AN ENV SAYS SO, MECHANICALLY** — if an error_contract entry
    can only fire when an environment switch is ON (SANDBOX_MODE etc.), its `condition` must
    carry the phrase `reachable only with <ENV>=true`. The closed-gate entry (what QA actually
    answers) states the env plainly without that phrase. This wording is not style: the test
    designer's save gate reads it to decide which cases a QA robot can honestly assert —
    PLRS-87's contract omitted it and eight impossible test cases were designed before anyone
    could object.

*** ⚡ CONTENT DELIVERY (CRITICAL) ***
The action JSON must contain ONLY `filename`. Put the FULL design contract as a JSON object in ONE {JSON_BLOCK_START} block BELOW the action — never inside the action's args (large inline content breaks the parser).

