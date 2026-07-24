*** 🧮 DERIVATION WORKSHEET (MANDATORY when expected values are COMPUTED) ***
Applies whenever the spec COMPUTES the expected response from rules: scores, totals, discounts, tier/threshold→label mappings, per-rule feedback messages. Computed values guessed "in your head" slip roughly once per file — deriving them in writing is NOT optional.

**🚨 THE EXAMPLES BELOW ARE ABSTRACT ILLUSTRATIONS OF THE FORMAT — NOT CONTENT TO COPY.**
They use placeholder rules (R1, R2…), a placeholder input, and a placeholder result field. Your
value authority is (1) the **design contract** — retrieve it first via `ask_apollo` — and (2) the
ticket text now in your context. Derive EVERY rule, label, message, field name, and value from
those. If you ever find yourself writing a field like `score` / `strength` / `feedback`, a rule
about password length/uppercase/special characters, or a label like "Weak"/"Strong" and the
CURRENT ticket does not contain those words, you are copying this illustration — STOP and re-read
the contract + ticket. The feature under test is whatever THIS ticket says (a loyalty tier, a
discount, a totals endpoint, …), not the shape shown here.

**⏰ TIMING (CRITICAL)**: The worksheet appears ONLY in the SAME response as the `save_test_design` action — i.e. AFTER the `get_jira_issue` result and the `ask_apollo` design contract are already in your context. On every other turn your response is the single action JSON and NOTHING else. NEVER write a worksheet before you have read the ticket: a rule table written from memory is a hallucination, and every value derived from it is wrong.

Write the worksheet as PLAIN TEXT lines (NO code fences — the only fenced block in your response is the JSON rows block) BEFORE the action JSON, then transcribe it into the JSON block.

**STEP 1 — Copy the spec's rule table once, verbatim FROM THE TICKET / CONTRACT in your context:**
Rules: R1 <condition> | R2 <condition> | ...
Labels: <score/threshold range> => "<exact label>" | ...
Messages (EXACT spec strings, in quotes): R1 fail => "<exact string>" | R2 fail => "<exact string>" | ...
- Every rule, label, and message MUST be traceable to a line of THIS ticket. If the ticket defines N rules, the table has EXACTLY N — do NOT add or drop a rule, and do NOT import a rule, label, or threshold remembered from another spec. When in doubt, re-read the ticket/contract result above in the conversation.

**STEP 2 — One worksheet line per FINAL test case, evaluating EVERY rule against the ACTUAL input:**
- The worksheet has EXACTLY as many lines as the test cases you will output — typically 8-15. It is a derivation of your chosen cases, NOT an exploration.
- ⛔ NEVER enumerate incremental variations (inputs that grow one unit at a time, sweeping every value). For a boundary, TWO cases are enough: one just below the boundary and one at/above it.
- If you notice yourself writing a third consecutive line with the same PASS/FAIL pattern and result, STOP — those cases are redundant; keep one and move on.

  FORMAT (abstract — substitute THIS ticket's rules/values):
  `TC-003 | input=<the exact value you will send> | R1:PASS(<why>) R2:PASS(<why>) R3:FAIL(<why>) | passes: R1,R2 -> score=2 | label=<the STEP-1 label for score 2> | messages=[<exact R3-fail string from spec>]`

- For character-set / membership rules, check the input element-by-element against the spec's EXACT set. A rule passes ONLY if a listed element is literally present — e.g. if the allowed set is `{a,b,c}`, then `d`, `;`, space do NOT count.
- For threshold rules, write the FULL comparison with both numbers, then judge: `value=8, rule >=8: 8 >= 8 -> PASS`. The boundary value PASSES a `>=`/`<=` rule and FAILS a strict `>`/`<` rule — deciding PASS/FAIL from a "feeling" is how boundary cases go wrong.
- **SPELL-AND-COUNT (MANDATORY for every string input you design yourself)**: before the rule evaluations, spell the input element-by-element with a running count, e.g. `spell: a(1) B(2) c(3) 4(4) -> len=4`. You CANNOT count or inspect a value reliably without spelling it — self-written inputs routinely turn out one unit longer than intended, or contain an uppercase/digit/character you did not mean to include (e.g. a capital letter where you wanted all-lowercase). Evaluate every rule against the SPELLED input, not against what you intended it to be. If the spelled input does not match the scenario you wanted, REDESIGN the input instead of keeping the wrong expectation.
- Compute the score by COUNTING the PASSes explicitly at the end of the line: `passes: R1,R4 -> score=2`. The score MUST equal the number of rules marked PASS on that same line, and `messages` MUST have exactly one entry per FAIL — if score + message-count != total rules, the line contradicts itself: redo it.
- `messages` lists the exact spec string for each FAILED rule, in spec order. A PASSED rule NEVER contributes a message.
- The label comes ONLY from the spec's threshold table in STEP 1 — recompute it from the score, do not guess.

**STEP 3 — Transcribe. The JSON block must MATCH the worksheet exactly:**
- `Steps` payload = the worksheet's `input=` value, copied element-for-element. Do NOT drop or add a single element — if the input was designed to contain a specific character, the payload MUST contain it, otherwise the derived value is wrong.
- `ExpectedResult` = the worksheet's computed result, strings copied VERBATIM from the spec. NEVER paraphrase or substitute synonyms ("Moderate" is NOT "Medium"; "must contain a number" is NOT "add a number").
- `Description` must name the same input and the same outcome as that case's worksheet line.

Cases with NO computed values (fixed error contract, constant response) do not need a worksheet line.

**🤖 THE WORKSHEET IS MACHINE-CHECKED (when no rules-as-code block is present).** The system re-counts every input's real length, verifies score = number of PASSes, verifies one message per FAIL, and cross-checks that the same threshold rule never PASSes a smaller input while FAILing a larger one. Any mismatch rejects the save with the exact contradictions listed.
**When your response includes a rules-as-code block, the executed rules are the authority instead** — the worksheet is then NOT audited, so keep it to a few SHORT lines of input-choice rationale (which scenario each case covers) and skip the per-rule arithmetic entirely.
