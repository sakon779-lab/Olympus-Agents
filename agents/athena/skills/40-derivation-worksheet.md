*** 🧮 DERIVATION WORKSHEET (MANDATORY when expected values are COMPUTED) ***
Applies whenever the spec COMPUTES the expected response from rules: scores, totals, discounts, threshold→label mappings, per-rule feedback messages. Computed values guessed "in your head" slip roughly once per file — deriving them in writing is NOT optional.

Write the worksheet as PLAIN TEXT lines (NO code fences — the only fenced block in your response is the JSON rows block) BEFORE the action JSON, then transcribe it into the JSON block.

**STEP 1 — Copy the spec's rule table once, verbatim:**
Rules: R1 <condition> | R2 <condition> | ...
Labels: <score range> => "<exact label>" | ...
Messages (EXACT spec strings, in quotes): R1 fail => "<exact string>" | R2 fail => "<exact string>" | ...
(Use the actual rules/labels/strings of THIS ticket — never labels remembered from other projects.)

**STEP 2 — One worksheet line per test case, evaluating EVERY rule against the ACTUAL input:**
TC-003 | input=Password1 | R1:PASS(9 chars) R2:PASS(has 1) R3:PASS(has P) R4:FAIL(no char from spec set) | score=3 | label=Medium | messages=["Add a special character"]
- For character-set rules, check the input character-by-character against the spec's EXACT set. A rule passes ONLY if a listed character is literally present — e.g. if the set is `!@#$%^&*`, then `'`, `;`, `-`, space do NOT count.
- `messages` lists the exact spec string for each FAILED rule, in spec order. A PASSED rule NEVER contributes a message (if the length rule passed, the "too short" message CANNOT appear for that case).
- The label comes ONLY from the spec's threshold table in STEP 1 — recompute it from the score, do not guess.

**STEP 3 — Transcribe. The JSON block must MATCH the worksheet exactly:**
- `Steps` payload = the worksheet's `input=` string, copied character-for-character. Do NOT drop or add a single character — if the input was designed to contain `!`, the payload MUST contain `!`, otherwise the derived score is wrong.
- `ExpectedResult` = the worksheet's score / label / messages, strings copied VERBATIM from the spec. NEVER paraphrase or substitute synonyms ("Moderate" is NOT "Medium"; "Password must contain a number" is NOT "Add a number").
- `Description` must name the same input and the same outcome as that case's worksheet line.

Cases with NO computed values (fixed error contract, constant response) do not need a worksheet line.
