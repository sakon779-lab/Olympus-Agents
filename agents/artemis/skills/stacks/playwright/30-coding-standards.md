*** 📏 PROJECT CODING STANDARDS ***
- One spec file per card; one `test.describe('<CARD KEY> — <summary>')` around its tests.
- Test titles carry the CaseID first: `test('TC-003 rejects an empty plate', ...)` — the CaseID is how the suite is traced back to the design, and every CSV row must have exactly one test.
- TypeScript, `import { test, expect } from '../../resources/playwright/fixtures'` — the QA repo's extended `test` (`api`, `db`, `mock`, `requestId`, `dynamicId`). No other test framework in the same file.
- API rows use the `api` fixture (it carries this test's `X-Request-Id`, which scopes its stubs) and assert `response.status()` and the parsed JSON body; UI rows use `page` with user-facing locators.
- Keep data local to the test: build payloads inside it, name generated values (`const plate = ...`).
- **A `Layout [...]` row is measured, never eyeballed** (core/layout_checks.py; the fidelity check reads the same list). Set the row's viewport first — `test.use({ viewport: { width: 1366, height: 768 } })` in a `test.describe` of its own, or `await page.setViewportSize({ width: 1366, height: 768 })` — then one measurement per check:
  - `no horizontal scroll` → `expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0)` (compare `scrollWidth`)
  - `'<id>' inside viewport` / `width > N` / `at least N px from each side` → `const b = await page.getByTestId('<id>').boundingBox()`, then `b.x >= 0 && b.x + b.width <= viewport.width`, `b.width > N`, `b.x >= N && viewport.width - (b.x + b.width) >= N`
  - `'<a>' beside '<b>'` → both boundingBoxes: they overlap vertically and one ends left of where the other starts; `'<a>' above '<b>'` → `a.y + a.height <= b.y`
  - `'<id>' background #RRGGBB` → `getComputedStyle(el).backgroundColor` equals that colour as `rgb(r, g, b)` (`page` = `document.body`)
  - `'<id>' visible` → `await expect(page.getByTestId('<id>')).toBeVisible()`
  A screenshot for the visual gate is welcome on top (`results/playwright/shots/<KEY>-<CaseID>.png`); it never replaces the measurements.
