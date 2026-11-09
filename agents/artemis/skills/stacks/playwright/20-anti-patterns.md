*** 🚫 ANTI-PATTERNS (DO NOT USE) ***
- ❌ `page.waitForTimeout(...)` / fixed sleeps — wait on a locator or a response instead.
- ❌ `test.only`, `test.skip` or `test.fixme` left in a delivered spec — they silently shrink the suite.
- ❌ Retries or `expect.soft` used to turn a red row green — a flaky row is reported, not hidden.
- ❌ Editing an expectation to match what the app returned — if the CSV is wrong, that is the finding.
- ❌ Tests that depend on each other's data or order, or on state left by a previous run.
- ❌ CSS/XPath chains that encode layout (`div > div:nth-child(3)`) when a role, label or test id exists.
- ❌ Hardcoded hosts, ports, credentials or absolute dates — use config, fixtures and generated values.
- ❌ Running code inside the browser through a tool to "check" something — the spec is the check.
- ❌ `data: "<raw text>"` with a JSON `Content-Type` — Playwright JSON-ENCODES a string under that header,
  so `{bad` goes out as the valid JSON `"{bad"` and the server answers a different error. Malformed or
  exact bytes go as `data: Buffer.from("{bad")` (ONODE-46: four rows read as an app defect were this).
