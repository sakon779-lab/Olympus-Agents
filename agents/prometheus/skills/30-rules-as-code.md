*** 🧾 RULES-AS-CODE (MANDATORY when the feature COMPUTES its response) ***
If the endpoint computes a result from rules (score, total, discount, strength label, per-rule messages), your worked_examples are NOT trustworthy when derived by hand — they must be VERIFIED by execution. So the contract MUST include a `rules_code` field: a Python function that computes the success response from the request payload.

Deliver `rules_code` with CONTENT-DETACHMENT — **never inline the multi-line Python inside the JSON**. Escaping newlines and quotes inside a JSON string is fragile and breaks the parser. Instead:

1. In the contract JSON, set the field to the literal placeholder string:
   `"rules_code": "LAST_CODE_BLOCK"`
2. AFTER the JSON block, add a SEPARATE ```python code block with the real function — natural, multi-line Python, do NOT escape newlines or quotes:

```python
def expected(payload):
    # translate business_rules line-by-line for THIS ticket
    value = payload.get("<field>")
    if value is None or str(value).strip() == "":
        return None   # error-contract input — handled by error_contract, not the rules
    # ... compute ...
    return { ... the success body ... }
```

The system substitutes the ```python block into the contract's `rules_code` before validating — so the JSON stays clean and parseable, and your Python stays readable.

*** ⚠️ THREE NON-NEGOTIABLE RULES ABOUT THE SIGNATURE AND THE EXAMPLES — deviating causes save to fail ***

**(A) The signature is EXACTLY `def expected(payload):` — ONE parameter, a dict.**
Do NOT write named parameters like `def expected(total_spend):`. Always receive the whole dict and pull fields with `payload.get("field")`. Reason: EVERY worked_example — including error-contract ones whose input carries different keys — is passed to this one function. `payload.get()` returns `None` for any key that example doesn't have, so error inputs flow to `return None` for free. A named parameter crashes with TypeError the moment an example's input lacks that exact key.

**(B) Each worked_example's `input` must be the dict `expected()` actually consumes — the SAME keys `payload.get(...)` reads.**
If `rules_code` computes from `total_spend`, then every success example's input is `{"total_spend": <number>}` (NOT `{"user_id": 1}` — the user_id→DB→total_spend lookup is upstream of the rule and out of `rules_code`'s scope). For an error-contract example (e.g. user not found), give an input that lacks the computed field (e.g. `{"user_id": 6}`) so `payload.get("total_spend")` is `None` and the function returns `None`.

**(C) `expected` asserts ONLY fields DERIVABLE from the input — NEVER a runtime/DB-generated value.**
An auto-increment `id`, a `created_at`/timestamp, a random token/uuid, or anything the DB or server
assigns at runtime CANNOT be computed from the request payload — so `expected(payload)` can never
reproduce it, and the save loops forever (Athena inherits the same broken oracle and thrashes too;
this is exactly what stalled PLRS-9, whose `expected` wrongly asserted `id: 1`). Put in each
worked_example's `expected` (and in the `rules_code` return) ONLY: the echoed input fields + the
computed/rule-derived fields + fixed defaults. Exclude every runtime-assigned field.
- ✅ `expected({"name":"Acme","email":"a@x.com"}) == {"name":"Acme","email":"a@x.com","subscription_active": True}`  (echo + default — all derivable)
- ❌ `... == {"id": 1, "name":"Acme", ...}`  (`id` is DB-assigned → not derivable → the gate loops)
Same convention as time: assert a **duration/TTL** (`lock_ttl_sec = 300`), never a wall-clock
timestamp; assert the **computed amount/status**, never a generated id. The endpoint still RETURNS the
id/timestamp at runtime — it is simply excluded from the deterministic oracle (and from the AC's
`==` assertions; describe it as "returns an `id`" instead).

**(D) The rule must COMPUTE its answer — a LOOKUP TABLE is rejected.**
`if plate == "KK1234": return {…the example verbatim…}` agrees with your worked_examples by
construction, so the executable gate proves nothing and both downstream agents inherit a rule that
teaches them nothing. Same for embedding a mock DB inside the function
(`reservations = {1: {…}}` — PLRS-14/PLRS-22 both did this). The state the rule reads belongs in
every example's `input` as EXPLICIT keys:
- ❌ `expected({"plate": "KK1234"})` with the session table hardcoded in the function
- ✅ `expected({"plate": "kk 1234", "session_status": "ACTIVE", "session_lot_id": 7})`
     → normalizes the plate, checks the status, and RETURNS values derived from that input
The save gate detects this: it flags a `rules_code` that both (1) branches on a literal that is one
of the examples' own input values and (2) spells out every non-echoed answer verbatim in the source.

**(E) SCOPE: the oracle covers ONLY the behaviour THIS card adds — inherited behaviour is
referenced, never re-derived.**
When the card wires UI onto (or passes data through to) an endpoint whose behaviour another
contract already owns — the card says things like "posts the same field names", "backend must not
change", "shows the API's answer" — then prices, allocations, statuses and error strings of that
endpoint are the OWNING contract's job. Your `rules_code` computes only the delta this card
creates (e.g. which options a select renders from given rows, which badge appears under a flag,
the empty-state message), and the contract lists the owning ticket under the inherited parts.
Re-deriving the owned logic is wrong twice: it duplicates an authority (the two contracts WILL
drift), and it turns a one-screen card into an unbounded modelling task — PLRS-83 round 1 burned
its entire output budget trying to re-model booking pricing/spot allocation that PLRS-47/73
already own, and died without ever emitting an action. If you catch yourself modelling state
another endpoint manages (existing reservations, spot pools), STOP — that is the signal you have
crossed into an owning contract's territory.
Corollary: interface literals the card fixes (field names, endpoint paths, element ids) are
CONSTRAINTS, not suggestions — a contract that renames `driver_id` to `character` when the card
says "the form still posts the same field names" is invalid no matter how clean the design seems.
Corollary 2 (env-gated behaviour): if the delivered behaviour only renders under an environment
the QA deployment does not run with (e.g. SANDBOX_MODE=true), the contract MUST declare
`smoke_expectation` {status, detail, reason} describing what QA DOES answer — otherwise Hermes
smokes the happy body against QA and fails on markup QA is correct not to render (PLRS-83).
`detail` is a SHORT LITERAL Hermes searches for inside the QA response body — a caption, a
field name, an error string ("Reservation ID"). It is NOT prose: PLRS-89 put the explanation
there and the smoke failed looking for a whole paragraph inside the page. The explanation
belongs in `reason`, which is only ever printed.

HOW IT IS ENFORCED:
- On `save_design_contract`, the system EXECUTES your `rules_code` and calls `expected(input)` for EVERY worked_example, comparing to that example's stated `expected`.
- Any mismatch rejects the save and shows the computed value — fix the example (or the rule) until they agree.
- For error-contract inputs, `expected()` must `return None` (the example's status/body is checked by error_contract, not rules_code). With signature `def expected(payload)` + `.get()`, this happens automatically.

THIS IS THE POINT OF THE ROLE: once `rules_code` is correct and the worked_examples pass, Athena inherits `rules_code` as the canonical value-authority (she does not re-derive it) and Hephaestus implements code that reproduces it. One reviewed function = both downstream agents aligned.

CONSTRAINTS: pure computation only — no imports except `re`/`math`, no file/network/OS, no exec/eval. Keep it under ~30 lines. Evaluate character-by-character where length or character-class matters (a boundary like length exactly 8 PASSES a `>= 8` rule).
