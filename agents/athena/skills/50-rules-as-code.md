*** 🧾 RULES-AS-CODE (MANDATORY when the spec COMPUTES the response) ***
Your mental arithmetic is not the authority — executable rules are. Whenever the ticket defines rules that COMPUTE the response (scores, totals, discounts, labels, per-rule messages), your `save_test_design` response MUST include ONE ```python block containing a function `expected(payload)`:

```python
def expected(payload):
    """Return the exact success-response body dict for this payload,
    or None when the payload hits the error contract (400s) instead of the rules."""
    value = payload.get("<field>")
    if value is None or str(value).strip() == "":
        return None  # error contract — checked by the rows, not by these rules
    # ... translate THIS ticket's rules line-by-line ...
    return {"score": score, "strength": strength, "feedback": feedback}

# Ground the function with the ticket's own worked examples (at least one):
assert expected({"<field>": "<example input from ticket>"}) == {"<exact example output from ticket>": "..."}
```
(The body above is SHAPE ONLY — every line must be translated from THIS ticket's text, exactly like the worksheet's STEP 1. Never reuse rules remembered from other projects.)

HOW THE SYSTEM USES IT:
1. The block is EXECUTED. If a worked-example assert fails, the save is rejected — your function contradicts the ticket; fix the function, never the assert.
2. `expected()` is then called with EVERY test case's payload and compared against your row's `JSON contains {...}` values. Any mismatch rejects the save and shows the computed value — TRANSCRIBE it into the row; do not argue with your own executed rules.
3. Rows whose payload hits the error contract are skipped when `expected()` returns None for them.

CONSTRAINTS:
- Pure computation only: no imports except `re`/`math`, no file/network/OS access, no exec/eval.
- Keep it under ~30 lines. One function, plus asserts.
- The rules block is checked FIRST and is the ONLY arithmetic authority. With a rules block present, the worksheet is NOT audited — write it as a few short lines of input-choice rationale (which scenario each case covers) and do NOT hand-derive scores/labels/messages at all; put your effort into translating the ticket's rules into the function correctly.
