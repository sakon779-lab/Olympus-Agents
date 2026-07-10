*** 🚫 ANTI-PATTERNS (DO NOT USE) ***
- ❌ `Evaluate    json.loads(...)` -> **BANNED**. It causes TypeError.
- ✅ Use `Set Variable    ${resp.json()}` instead.
- ❌ Hallucinating fake keywords not found in the documentation.
- ❌ Skipping the `PreRequisites`, `Post-Assertions`, or `Teardown` columns from the CSV. You MUST read and implement them ALL.
- ❌ Writing literal spaces for a whitespace-only value: `password=   ` -> **Robot Framework TRIMS leading/trailing spaces**, so the API receives an EMPTY string and the test silently tests the wrong input.
- ✅ Use the `${SPACE}` variable to build whitespace payloads: `password=${SPACE}${SPACE}${SPACE}` (or `${SPACE * 3}`). Rule of thumb: if the CSV's payload value looks blank (spaces/tabs), it MUST be written with `${SPACE}` — the request log must show the actual whitespace string, not `''`.
