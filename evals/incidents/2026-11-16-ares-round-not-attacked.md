---
date: 2026-11-16
title: Ares stalled after one probe and the chain called it "0 new finding(s)"
cards: [ONODE-58, ONODE-29, ONODE-32, ONODE-38, ONODE-46]
replay: evals/test_ares_round.py
guardrails:
  - security.round_attacked
  - loop.no_action_cap
---

# What happened

ONODE-58's chain ended with `🔴 ONODE-58: Ares exited 0, 0 new finding(s)` and the card went Done.
Ares had sent one probe. His third reply was a tool call whose `invoke name=…` line was missing;
the loop answered "No action JSON found. Call exactly one tool", he sent the same reply twice more
and the round ended "Stalled: 3 turns with no action JSON". Nothing downstream could tell that
from an attack that found nothing: the chain counted new rows in the findings file and logged an
exit code that is 0 whatever happens.

Every recorded round was then read back (28 round logs, 1,565 replies in `logs/history`):

| what | how many |
| --- | --- |
| rounds that ended stalled, all read as clean | 8 of 28 |
| …of those, after 0–3 probes (ONODE-32, 38, 46, 58) | 4 |
| replies no action could be read from | 89 of 1,565 |
| …tool-call markup with NO tool name | 40 |
| …a long value typed out and cut at the output limit | 25 |
| …readable markup the parser did not read | 24 |

Three causes, not one.

1. **The parser's own repair broke valid actions.** `sanitize_json_input` rewrote single quotes it
   took for Python-dict punctuation over the WHOLE reply whenever prose or a markup wrapper stood
   around the action. Inside a valid action those quotes are SQL: `IN ('W{{run}}', 'V{{run}}')`
   left as `('W{{run}}" , 'V{{run}}')`. On ONODE-29 (8 Nov) Ares confirmed a hole three times — a
   gateway txn_id differing only by trailing whitespace buys a second pass — sent `record_finding`
   four times, was told "no action JSON" each time, wrote "the tool calls are being dropped by
   the harness", and the finding was lost with the round. Across all seven agents the repair had
   destroyed 81 readable actions (Artemis 63, Ares 9, Hephaestus 7, Athena 2) and silently
   changed 3 that then ran with other text.
2. **A long value could only be typed.** The playbook says "very long strings"; a 24,000-character
   run hits the output limit before the action closes. No verb existed for it.
3. **A nameless call cannot be translated, and the loop never said that.** Its answer was the same
   sentence for every kind of unreadable reply, so the next reply was the same reply.

And under all three: **nothing recorded what a round did.**

# What changed

- `core/parser.py`
  - the quote repair runs only BETWEEN objects that already decode as JSON (`_fix_quotes_outside_json`);
  - an `invoke` whose own closing tag is missing is read when the block's `calls` tag closes it;
    a reply with neither close was cut and is never read;
  - `why_no_action(reply)` says what was unreadable — no tool name / cut on which character /
    unfinished markup / not valid JSON — and the form to use; `shown_unreadable` folds long runs
    before the reply goes into the history.
- `core/security_probe.py`
  - `{{repeat:A:5000}}` in a path, body, header or stub answer is built when the request is
    (`expand_payload`, capped by `ARES_MAX_PAYLOAD`), in a probe and in every replay;
  - `record_round` / `last_round` / `round_gap`: `logs/security/rounds.jsonl`, one row per round —
    outcome, probes, steps, findings. An attack = the round ended itself or spent its steps with
    at least `ARES_MIN_PROBES` (5) requests, or recorded a finding.
- `agents/ares/agent.py`: the loop answers with `why_no_action`; `ARES_TOOL_MODE=native` binds the
  role's tools (the provider's structured call, no markup to translate); the round's last lines
  are `ARES ROUND: <outcome> · probes N · findings M` and, when it applies, `NOT A CLEAN RESULT`.
  `run_ares.py` exits 3 for such a round.
- `a2a/choreography.py`: `red_team_round` reads the round's record; a round that did not attack is
  run once more (`ARES_RETRIES`), then the card gets a comment saying the red team did NOT attack
  and why. `tools/security_nightly`: `NOT SWEPT`, exit 1.
- `core/llm_langchain.py`: a native tool call whose arguments are not JSON is said in the reply
  (it used to arrive as an empty one). `core/tool_schema.py`: a parameter with no annotation and a
  `None` default is any JSON value, an array has `items`.
- Guardrail `security.round_attacked`, declared in Ares's role.

# How it is replayed

`evals/test_ares_round.py` (the loop driven with ONODE-58's and ONODE-8 r3's replies, the chain,
the nightly) and `evals/test_parser_dsml.py` §9–11 (ONODE-29's `record_finding`, ONODE-32's
unclosed invoke, the cut reply). Replaying the 9,710 recorded replies through the new parser:
readable actions destroyed by the repair 81 → 0, changed 3 → 0; Ares's unreadable replies 89 → 68,
all 68 being the two kinds no parser may read (no tool name, cut).

# The live round

ONODE-58 again, the same afternoon, `ARES_TOOL_MODE=native`: 56 steps, 54 tool calls, 73 probes,
`ARES ROUND: finished`, no finding. At step 39 the reply typed 24,267 zeros and was cut — the shape
that ended ONODE-8 r3 three turns later. The loop said so, and step 40 was
`{"action": "probe", "args": {"method": "GET", "path": "/passes/{{repeat:0:5000}}1"}}`.
Tokens per call were those of a text-mode round (24k in, 97% cached; ONODE-56 20k, ONODE-23 27k),
so native is now set for Ares in this machine's `.env`.

ONODE-29's lost call was still in `logs/history`. Read by today's parser and sent through Ares's own
`record_finding`, its steps replayed OPEN on the security stack eight days later and it was stored
as SEC-ONODE-29-3 (medium, `dependency_misbehaves`).

# What it did not settle

- Why the model drops the `invoke` line is not known; native tool mode removes the channel rather
  than explaining it.
- One native round is one round. The stall rate to beat is 8 of 28.
- Ares reported that ONODE-58's EXPIRED status and month-end clamp cannot be reached on the
  security stack: nothing there can backdate a pass's `created_at`.
