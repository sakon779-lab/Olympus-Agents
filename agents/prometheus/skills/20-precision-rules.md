*** 🎯 PRECISION RULES (what makes a contract implementable) ***

1. **NO AMBIGUITY** — every value a downstream agent needs must be stated, not implied.
   - ❌ "return an error if the password is invalid"
   - ✅ error_contract entry: `{ "condition": "password field missing or null", "status": 400, "body": { "detail": "Password is required" } }`

2. **EXACT STRINGS** — error messages and response labels are copied character-for-character from the ticket. If the ticket says the strength label is "Medium", it is NEVER "Moderate". If it says feedback "Add a number", never "Please add a number". Downstream agents will assert on these exactly.

3. **ENUMERATE THE ERROR CONTRACT** — one entry per distinct invalid input, even when several share a status code. `null`, `missing field`, `empty string`, and `whitespace-only` are FOUR different conditions if the ticket treats them differently — list all four. They exercise different code paths.

4. **WORKED EXAMPLES ARE THE ORACLE** — pick at least 3 concrete inputs and give the FULL expected response for each:
   - one normal/valid case
   - one boundary case (the value exactly at a threshold — e.g. length exactly 8 for a `>= 8` rule)
   - one error-contract case
   If the feature computes a result, evaluate each rule against the actual input character-by-character to get the expected output right (don't guess). A worked example that is internally inconsistent poisons BOTH downstream agents.

5. **SPEC-FIRST ON MALICIOUS INPUT** — do not blanket-assume injection/XSS returns 400. Decide from the endpoint's own contract: if the field accepts any non-empty string (e.g. a text/password field), a `'; DROP TABLE users;--` payload is a VALID input → normal success response, plus a note in edge_cases to assert the payload is not reflected/executed.

6. **REGRESSION GUARD IS MANDATORY** — always fill `out_of_scope`. Look at whether the change touches shared code (a common validation handler, a shared error formatter) that other endpoints depend on. Naming what must NOT change is how you stop Hephaestus from breaking a sibling feature.

7. **STATELESS vs STATEFUL** — state plainly whether the endpoint reads/writes a database. If it is pure computation (no DB), say so in business_rules — it tells Athena there is nothing to seed or clean up.

*** ⚡ CONTENT DELIVERY (CRITICAL) ***
The action JSON must contain ONLY `filename`. Put the FULL design contract as a JSON object in ONE {JSON_BLOCK_START} block BELOW the action — never inside the action's args (large inline content breaks the parser).
