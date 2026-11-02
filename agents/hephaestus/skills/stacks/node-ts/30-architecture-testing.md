*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***
1. **THE CONTRACT DRIVES THE TESTS**: one test per behaviour the contract names — the happy path,
   each error case with its status and message VERBATIM, and the worked examples as exact expected
   values. A test that asserts something the contract does not say is a guess, not a spec.
2. **ONE BEHAVIOUR PER TEST**: `it("returns 404 when the session does not exist", …)` — the name
   says what broke when it fails. No test depends on another test's leftovers.
3. **MOCK WHAT YOU DO NOT OWN**: an external HTTP service, the clock, randomness → `vi.mock` /
   `vi.useFakeTimers` / an injected fake. Never mock the module under test, and never mock a
   function just to make an assertion pass.
4. **HTTP HANDLERS**: test them through the app object the repo already exposes (e.g. `supertest`
   against the exported app, or the framework's own inject helper) — copy how the merged tests do
   it rather than starting a server on a port.
5. **RUN ONLY YOUR FILE WHILE ITERATING**: `npx vitest run tests/<feature>.test.ts`. Tests in other
   feature files belong to other cards; your duty toward them is not to break them.
6. **GREEN IS NOT PROOF BY ITSELF**: a test that cannot fail (no assertion, an assertion on the
   mock, a swallowed rejection) proves nothing — make sure each test fails without your change.
