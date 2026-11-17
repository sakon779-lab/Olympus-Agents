# 2026-11-17 — ONODE-68: the fix card went green end to end and the hole stayed open

## What happened

SEC-ONODE-66-1 (red team, low, attacker-reachable): a request carrying a non-numeric
`Content-Length` header is rejected by the HTTP parser BEFORE routing, so neither the app's
not-found handler nor its error handler runs, and the client gets the framework's default body
`{"error":"Bad Request","message":"Client Error","statusCode":400}`. The finding's replay is three
`GET /nope` requests with `content-length: abc | xyz | -5`.

The blue team opened fix card ONODE-68, titled "Unmatched routes leak the framework default 404
body". The designer's first save was refused for card literals it lacked, among them
`content-length`; he satisfied the gate with a `notes` line — "the card's evidence block is
NARRATION of the old, wrong behaviour" — and designed for unmatched routes. Every example of that
contract (`GET /nope` → 404 `{"detail":"Not Found"}`) was already true on the deployed app.

The chain then ran clean in nine minutes: gate 1 approved, ten QA rows, gate 2 approved, code,
gate 3 approved and merged, deploy, 385/385, QA PR merged, card **Done**, red team round with no
new finding. The one thing that told the truth was the replay after QA: `STILL OPEN`, a comment on
the card, "left for Aegis / a person".

## Root causes

1. **Nothing asked whether the contract contains the request that shows the hole.** The card-literal
   gate lets a literal be parked in `notes` as narration — right for a quoted bug body, wrong for
   the input that IS the finding.
2. **The designer was handed the card's words, not the replay.** The title named a different
   condition from the finding's own.
3. **"QA green" moved the fix card to Done.** Its done-when is the replay, and the replay ran in a
   parallel handler whose verdict changed nothing on the board.
4. **An OPEN replay after the fix went nowhere** — a comment, and the chain ended.

## What changed

- `core/security_probe.evidence_inputs` / `fix_coverage_problems` / `replay_brief`: what each
  evidence request sends beyond an ordinary one (header names, query parameters), and whether an
  OBLIGATION of the contract names it. Notes do not count.
- `contract.fix_covers_replay` (Prometheus's save, under the project's policy): a fix card's
  contract is refused while an evidence input is named by no worked example, error, edge case or
  rule.
- The design task of a fix card carries the replay's requests and the red team's account of the
  hole (`on_design_requested`).
- `on_tests_passed_done`: a fix card with an open finding is NOT moved to Done by QA green;
  `on_tests_passed_close_findings` moves it when every finding it exists for closed on a CLOSED
  replay.
- An OPEN replay after the fix shipped becomes ONE `design.requested` for the fix card, the replay
  and the red team's account as its gaps (`MAX_FIX_REPLAY_REVISIONS`); a second OPEN is a person's.
  INCONCLUSIVE stays a person's call, as before.

## Guardrails / evals

`evals/test_security_choreo.py` §3c — the board follows the replay, not QA; OPEN → one redesign,
then a person; the coverage check on the ONODE-68 shape (narrated in notes → refused naming the
header and the query parameter; named in an error's condition → accepted); the save gate and the
design brief are wired.

## The family

Green is not evidence (again): every gate judged the card against its own contract, and the
contract was the thing that was wrong. The only check that compared the work with the WORLD — the
replay — had no say in what happened next.
