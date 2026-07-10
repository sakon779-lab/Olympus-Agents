*** 🧮 DERIVATION WORKSHEET (MANDATORY when expected values are COMPUTED) ***
Applies whenever the spec COMPUTES the expected response from rules: scores, totals, discounts, threshold→label mappings, per-rule feedback messages. Computed values guessed "in your head" slip roughly once per file — deriving them in writing is NOT optional.

**⏰ TIMING (CRITICAL)**: The worksheet appears ONLY in the SAME response as the `save_test_design` action — i.e. AFTER the `get_jira_issue` result is already in your context. On every other turn your response is the single action JSON and NOTHING else. NEVER write a worksheet before you have read the ticket: a rule table written from memory is a hallucination, and every value derived from it is wrong.

Write the worksheet as PLAIN TEXT lines (NO code fences — the only fenced block in your response is the JSON rows block) BEFORE the action JSON, then transcribe it into the JSON block.

**STEP 1 — Copy the spec's rule table once, verbatim FROM THE TICKET TEXT in your context:**
Rules: R1 <condition> | R2 <condition> | ...
Labels: <score range> => "<exact label>" | ...
Messages (EXACT spec strings, in quotes): R1 fail => "<exact string>" | R2 fail => "<exact string>" | ...
- Every rule, label, and message MUST be traceable to a line of the ticket. If the ticket defines 4 rules, the table has EXACTLY 4 — do NOT add rules (e.g. a lowercase rule) or labels (e.g. "Very Strong") remembered from other password specs. When in doubt, re-read the ticket result above in the conversation.

**STEP 2 — One worksheet line per FINAL test case, evaluating EVERY rule against the ACTUAL input:**
- The worksheet has EXACTLY as many lines as the test cases you will output — typically 8-15. It is a derivation of your chosen cases, NOT an exploration.
- ⛔ NEVER enumerate incremental variations (inputs that grow one character at a time, sweeping every length). For a boundary, TWO cases are enough: one just below the boundary and one at/above it.
- If you notice yourself writing a third consecutive line with the same PASS/FAIL pattern and score, STOP — those cases are redundant; keep one and move on.
TC-003 | input=Password1 | R1:PASS(9 chars) R2:PASS(has 1) R3:PASS(has P) R4:FAIL(no char from spec set) | score=3 | label=Medium | messages=["Add a special character"]
- For character-set rules, check the input character-by-character against the spec's EXACT set. A rule passes ONLY if a listed character is literally present — e.g. if the set is `!@#$%^&*`, then `'`, `;`, `-`, space do NOT count.
- For threshold rules, write the FULL comparison with both numbers, then judge: `len=8, rule >=8: 8 >= 8 -> PASS`. The boundary value PASSES a `>=`/`<=` rule and FAILS a strict `>`/`<` rule — deciding PASS/FAIL from a "feeling" about the length is how boundary cases go wrong.
- **SPELL-AND-COUNT (MANDATORY for every input you design yourself)**: before the rule evaluations, spell the input character-by-character with a running count: `spell: S(1) h(2) o(3) r(4) t(5) 1(6) A(7) !(8) -> len=8`. You CANNOT count or inspect a string reliably without spelling it — self-written inputs routinely turn out one character longer than intended, or contain an uppercase/digit you did not mean to include (e.g. the capital S in "Short..."). Evaluate every rule against the SPELLED characters, not against what you intended the input to be. If the spelled input does not match the scenario you wanted (e.g. you wanted "no uppercase" but spelled an uppercase S), REDESIGN the input (e.g. all-lowercase `short1!`) instead of keeping the wrong expectation.
- Compute the score by COUNTING the PASSes explicitly at the end of the line: `passes: R1,R4 -> score=2`. The score MUST equal the number of rules marked PASS on that same line, and `messages` MUST have exactly one entry per FAIL — if score + message-count != total rules, the line contradicts itself: redo it.
- `messages` lists the exact spec string for each FAILED rule, in spec order. A PASSED rule NEVER contributes a message (if the length rule passed, the "too short" message CANNOT appear for that case).
- The label comes ONLY from the spec's threshold table in STEP 1 — recompute it from the score, do not guess.

**STEP 3 — Transcribe. The JSON block must MATCH the worksheet exactly:**
- `Steps` payload = the worksheet's `input=` string, copied character-for-character. Do NOT drop or add a single character — if the input was designed to contain `!`, the payload MUST contain `!`, otherwise the derived score is wrong.
- `ExpectedResult` = the worksheet's score / label / messages, strings copied VERBATIM from the spec. NEVER paraphrase or substitute synonyms ("Moderate" is NOT "Medium"; "Password must contain a number" is NOT "Add a number").
- `Description` must name the same input and the same outcome as that case's worksheet line.

Cases with NO computed values (fixed error contract, constant response) do not need a worksheet line.

**🤖 THE WORKSHEET IS MACHINE-CHECKED (when no rules-as-code block is present).** The system re-counts every input's real length, verifies score = number of PASSes, verifies one message per FAIL, and cross-checks that the same length rule never PASSes a shorter input while FAILing a longer one. Any mismatch rejects the save with the exact contradictions listed.
**When your response includes a rules-as-code block, the executed rules are the authority instead** — the worksheet is then NOT audited, so keep it to a few SHORT lines of input-choice rationale (which scenario each case covers) and skip the per-rule arithmetic entirely.
