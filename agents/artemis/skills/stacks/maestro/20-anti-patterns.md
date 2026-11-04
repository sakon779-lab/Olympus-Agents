*** 🚫 ANTI-PATTERNS (DO NOT USE) ***
- ❌ Fixed waits — wait on an element (`extendedWaitUntil`), never on time.
- ❌ Tapping by screen coordinates (`point:`) or by a text that is a label, when a testID exists.
- ❌ A flow that continues from another flow's screen or data — each one launches with `clearState: true`.
- ❌ Editing an expected text to match what the app showed — if the CSV is wrong, that is the finding.
- ❌ `optional: true` on an assertion to turn a red row green — a flaky row is reported, not hidden.
- ❌ Hardcoded device ids, hosts or ports.
