*** 📏 PROJECT CODING STANDARDS ***
- One spec file per card; one `test.describe('<CARD KEY> — <summary>')` around its tests.
- Test titles carry the CaseID first: `test('TC-003 rejects an empty plate', ...)` — the CaseID is how the suite is traced back to the design, and every CSV row must have exactly one test.
- TypeScript, `import { test, expect } from '../../resources/playwright/fixtures'` — the QA repo's extended `test` (`api`, `db`, `mock`, `requestId`, `dynamicId`). No other test framework in the same file.
- API rows use the `api` fixture (it carries this test's `X-Request-Id`, which scopes its stubs) and assert `response.status()` and the parsed JSON body; UI rows use `page` with user-facing locators.
- Keep data local to the test: build payloads inside it, name generated values (`const plate = ...`).
