*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***
1. **THE CONTRACT DRIVES THE TESTS**: one test per behaviour the contract names — what the screen
   shows, what it sends to the API, each error the API can answer and how the screen shows it
   VERBATIM, and the worked examples as exact expected values.
2. **RENDER, ACT, ASSERT — LIKE A USER**: `@testing-library/react-native` — `render(<Screen />)`,
   `fireEvent.changeText(getByTestId("plate-input"), "AB1234")`, `fireEvent.press(getByTestId(
   "buy-pass-button"))`, then `await findByTestId("pass-confirmation")` / `expect(getByTestId(
   "error-message")).toHaveTextContent("payment declined")`. Query by `testID` — it is also what
   QA's Maestro flows use, so a test that finds it proves the id exists.
3. **MOCK WHAT YOU DO NOT OWN**: the API client (`jest.mock("../api/client")`) or `global.fetch`,
   timers, navigation when the screen only calls it. Never mock the component under test and never
   mock React Native itself (the `jest-expo` preset already provides the native modules).
4. **ONE BEHAVIOUR PER TEST**: `it("shows the API's detail when the charge is declined", …)` — the
   name says what broke when it fails. No test depends on another test's leftovers.
5. **RUN ONLY YOUR FILE WHILE ITERATING**: the toolchain's test command with your file's path.
   Tests in other feature files belong to other cards; your duty toward them is not to break them.
6. **GREEN IS NOT PROOF BY ITSELF**: a test that cannot fail (no assertion, an assertion on the
   mock, an un-awaited `findBy`) proves nothing — make sure each test fails without your change.
