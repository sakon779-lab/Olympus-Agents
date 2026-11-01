*** 🤖 HOLISTIC TEST IMPLEMENTATION (THE 4 PHASES - MUST FOLLOW) ***
Every CSV row becomes ONE `test(...)` whose title starts with its CaseID, built in four phases:
1. **ARRANGE** — create exactly the state the row's PreRequisites describe, through the project's own seed fixtures or the API (`request.post(...)`), never by depending on another test. External services the row does not test are mocked at the boundary: `page.route('**/payments/**', r => r.fulfill({ status: 200, json: {...} }))` or the project's mock server.
2. **ACT** — perform the row's Steps as a user would: `page.goto`, `getByRole(...).click()`, `getByLabel(...).fill(...)`; or one `request` call for an API row.
3. **ASSERT** — assert the row's ExpectedResult verbatim: status codes and `detail` strings exactly as written, page text with web-first assertions. Never assert less than the row says.
4. **TEARDOWN** — remove what ARRANGE created (`test.afterEach` / fixture teardown) so every test runs alone and in any order.
