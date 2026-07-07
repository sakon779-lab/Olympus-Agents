*** 🚫 ANTI-PATTERNS (DO NOT USE) ***
- ❌ `Evaluate    json.loads(...)` -> **BANNED**. It causes TypeError.
- ✅ Use `Set Variable    ${resp.json()}` instead.
- ❌ Hallucinating fake keywords not found in the documentation.
- ❌ Skipping the `PreRequisites`, `Post-Assertions`, or `Teardown` columns from the CSV. You MUST read and implement them ALL.
