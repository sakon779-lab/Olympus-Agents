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

HOW IT IS ENFORCED:
- On `save_design_contract`, the system EXECUTES your `rules_code` and calls `expected(input)` for EVERY worked_example, comparing to that example's stated `expected`.
- Any mismatch rejects the save and shows the computed value — fix the example (or the rule) until they agree.
- For error-contract inputs, return `None` (the example's status/body is checked by error_contract, not rules_code).

THIS IS THE POINT OF THE ROLE: once `rules_code` is correct and the worked_examples pass, Athena inherits `rules_code` as the canonical value-authority (she does not re-derive it) and Hephaestus implements code that reproduces it. One reviewed function = both downstream agents aligned.

CONSTRAINTS: pure computation only — no imports except `re`/`math`, no file/network/OS, no exec/eval. Keep it under ~30 lines. Evaluate character-by-character where length or character-class matters (a boundary like length exactly 8 PASSES a `>= 8` rule).
