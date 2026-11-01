*** 📏 PROJECT CODING STANDARDS ***
- One spec file per card; one `test.describe('<CARD KEY> — <summary>')` around its tests.
- Test titles carry the CaseID first: `test('TC-003 rejects an empty plate', ...)` — the CaseID is how the suite is traced back to the design, and every CSV row must have exactly one test.
- TypeScript, `import { test, expect } from '@playwright/test'` (or the project's extended `test` from its fixtures file). No other test framework in the same file.
- API rows use the `request` fixture and assert `response.status()` and the parsed JSON body; UI rows use `page` with user-facing locators.
- Keep data local to the test: build payloads inside it, name generated values (`const plate = ...`).
