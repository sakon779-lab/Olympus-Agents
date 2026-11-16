# 2026-11-16 — ONODE-68: the designer was refused 21 times for three words that were in the contract

## What happened

ONODE-68 is the fix card the blue team opened for SEC-ONODE-66-1. Its description carries the
replay's evidence the way every such card does — a JSON body quoted inside a string:

    "body": "{\"error\":\"Bad Request\",\"message\":\"Client Error\",\"statusCode\":400}"

Prometheus's first save was refused for seven card literals missing from the contract; his second
covered four. The remaining three were `error\`, `message\` and `statusCode\` — each ending in a
backslash. He had written error, message and statusCode. He sent the same contract twenty more
times, received the identical refusal twenty more times, and the round ended at max_steps in under
four minutes. No escalation was printed and no BLOCKED exit was offered.

## Root causes

1. **The literal pattern did not know an escaped quote.** `["']([^"'\s]{3,60})["']` on
   `\"error\":` matches from the first quote to the next and captures `error\`. A backslash before
   a quote escapes the quote; it is never part of what the card names.
2. **This rejection was outside the "same rejection" counter.** The card-literal check runs after
   `save_design_contract` itself has succeeded, and the counter only looked at
   `not res.get("success")`. The escalation ("change only the named fields … or stop, it is accepted
   as BLOCKED") and the honest exit therefore never applied to it. One truth — "a save was
   refused" — counted in one of the two places it happens.

## What changed

- `_card_literal_tokens` un-escapes `\"` and `\'` before reading the card.
- `_count_rejection` / `_rejection_escalation` / `_stopped_on_rejection`: one counter for every way
  a save is refused; the escalation at the third identical refusal as before, and the round is now
  STOPPED at the sixth (`MAX_IDENTICAL_REJECTIONS`) with a BLOCKED verdict quoting the refusal —
  the escalation text had always said "a sixth identical attempt costs the round", and nothing
  enforced it.
- `loop.same_rejection_escalation` in the registry names the new site.

## Guardrails / evals

`evals/test_example_fields.py` — the ONODE-68 card shape yields `error`, `statusCode` with no
backslash and a contract naming them passes; the counter counts in a row and resets; the
card-literal branch goes through it and can stop the round.

## Family

Fix cards are written by an agent (Aegis) and read by a gate written for cards people type. The
same card would have been refused on any project; it was the first fix card whose evidence quoted a
body with keys the gate's length filter let through.
