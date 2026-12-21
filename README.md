# Olympus

Olympus is a team of LLM agents that runs the software lifecycle for a Jira card. It goes from requirement to a merged,
deployed, tested and red-teamed change. **Machine checks, not reviews, decide what gets through.** Each incident a card
uncovers becomes a guardrail, an eval that replays it, and a line in the record the next round learns from.

This README tells one card's story end to end: **ONODE-88**, 20 December 2026. It is the shortest way to see what
the agents do, where they go wrong, and how the platform catches it.

---

## The team

| Agent | Role | Delivers |
|---|---|---|
| **Themis** | Judge: gate 0 (is the card ready?), gate 1 (contract), gate 2 (test design), gate 3 (code review + merge) | verdicts, merges, the card's status on the board |
| **Prometheus** | Solution architect | the Design Contract: endpoints, errors, rules, worked examples, each obligation with an id and a test layer |
| **Iris** | UX/UI designer (cards people meet through a screen) | the contract's `ui` section + a mockup + the project's design system |
| **Athena** | Test designer | the acceptance test design (CSV), every row citing the obligations it proves |
| **Hephaestus** | Developer (stack read from the repo) | code, test first; PR |
| **Hermes** | Deploy | QA, security and perf stacks, schema migrations, smoke test |
| **Artemis** | QA automation | test scripts (Playwright / Robot / Maestro / k6) run against the deployed QA stack |
| **Ares** | Red team | attacks the card's deployment; records only findings that replay from scratch |
| **Aegis** | Blue team | triages a finding, designs a layered defence as a fix card, closes it only on a CLOSED replay |
| **Apollo** | Knowledge base | Jira, code, contracts, tests and results in one graph (Neo4j + vectors), answers everyone's questions |

The LLM agents run their step loop as a LangGraph graph, checkpointed after each turn. Each agent has a role file (`agents/<agent>/role.md`)
listing its tools and the guardrails that can refuse it. Those guardrails are code (`core/guardrails.py`).

```
Jira card ─► Themis gate 0 ─► Prometheus ─► gate 1 ─► Athena ─► gate 2 ─► Hephaestus ─► gate 3 (merge)
                                                                                           │
   fix card ◄── Aegis ◄── Ares (red team) ◄── Artemis (QA) ◄── Hermes (deploy) ◄───────────┘
```

---

## ONODE-88: a security hole, found, fixed, and proven closed

### How it started: an agent found a hole in a card that had passed every gate

**ONODE-86** added `GET /passes/{id}/cancellation?plate=…`, so a driver can read back why their parking pass was
cancelled. The card's ownership proof was the car's plate: answer only if the caller knows it. It went through
three chain rounds and every gate. QA ran 14 of 14 green and the card was moved to Done.

Then **Ares** attacked the deployed card. It found that a sibling endpoint, `GET /passes/{id}`, returns the plate in
clear to anyone. An attacker who knows only a pass id reads the plate there, then reads the driver's private
cancellation reason. Ares replayed the steps from an empty state before recording anything:

> **SEC-ONODE-86-1** — access control, medium. *"GET /passes/{id}/cancellation ownership check is void: the plate it
> demands is leaked in clear by GET /passes/{id}"*

**Aegis** triaged it. Before giving a verdict it had to state who the attacker is, what the attack gains, and who it
reaches. It confirmed the finding and opened the fix card **ONODE-88**. The project lets the chain start a fix on its
own only for severity *high* and above, so this one waited for a person. A person started it.

### Round 1 (22:27 to 22:43): fixed and merged, then QA main went red

- **Prometheus** received a design task carrying the finding's evidence requests (`GET /passes/1`, then
  `GET /passes/1/cancellation?plate=…`). The rule it worked under: a fix card is done when the replay stops showing
  the hole, not when tests go green. Its first save was refused by a structure check. The second passed Themis's
  gate 1. The design: mask the plate in `GET /passes/{id}` with the same helper that already masks the transaction id.
- **Hephaestus** wrote the test first and watched it fail, 8 of 16 red. The full suite then showed three *delivered*
  unit tests asserting the clear plate, while the contract said every delivered test must pass unedited.
  A delivered test is the spec, so he did not edit them. He called `report_contract_gap` and ended the round having
  delivered nothing.
- **Prometheus** answered the gap in a revision. It declared the delivered unit tests this card rewrites
  (`modifies.unit_tests`) and moved the obligations to the unit layer.
- **Hephaestus** finished the work:
  - all 32 obligation ids cited by a test;
  - a mutation check killed 2 of 2 mutants in the code the branch calls;
  - **Themis** reviewed and merged PR #98 (gate 3, auto mode, merge record on the PR).
- **Hermes** deployed to the functional, security and perf stacks: Liquibase schema check, smoke test, every
  contract endpoint answering.
- Without its own acceptance rows, the card's QA step was the regression of the whole suite: **415 of 425**.
  Ten delivered tests of **six other cards** (ONODE-8, 10, 12, 32, 58, 69) read a pass back and expected the plate
  in clear. Every failure was the same one-field diff:

  ```diff
  -   "plate": "ABC123",
  +   "plate": "****23",
  ```

The chain stopped, and QA main stayed red. That exposed two holes in the platform, not in the agents:

1. Red tests in more than two cards were classified as an **environment** problem, so the chain waited for a person.
   Here the cause was one behaviour this card had changed on purpose.
2. A card with no acceptance rows of its own had a regression-only path. That path recorded "failed" and did nothing
   else. The cross-card amendment that an Artemis round starts was never reached.

**Fix, `459421c`:** a run's failure list now carries a `SAME CHANGE` line when every failing test differs in the same
response field, and the card's contract names that field. That clears the environment verdict. The regression-only
path now starts the same single cross-card revision. A status diff (a rate limiter's 429) or a timeout is still
treated as the environment.

### Round 2 (22:49 to 23:03): other cards' tests amended, replay CLOSED

- **Prometheus** declared the ten rows in `modifies.cards` and wrote what each must now expect.
- **Athena** rewrote exactly those rows in the six cards' CSVs and added ONODE-88's own row: the replay closed over the
  real interface (QA #357).
  - The REM recall fired here for the first time on a live card, scored *helped*. Details in
    [what the platform learned](#what-the-platform-learned).
- **Hephaestus** opened a contract-only PR. The code had already shipped (node-demo #99).
- **Artemis** rewrote exactly those tests in their specs and wrote ONODE-88's own. The whole suite ran green on the
  deployed stack, and Themis merged QA #358.
- On QA green, the chain **replayed SEC-ONODE-86-1 with no LLM**. Result: **CLOSED**.
  - **Aegis**'s `close_finding` closed the finding. It only does that on a CLOSED replay.
  - **Themis** moved ONODE-88 to Done. A fix card is not moved by QA green alone; the replay decides.
- **Ares** attacked the fixed card once more and found nothing new.

Two chain rounds, about 36 minutes of wall time including the platform fix between them. **288 LLM calls**: 8.8M
input tokens (96% served from the provider's cache) and 95k output tokens, on `deepseek-v4-flash` and
`deepseek-reasoner`.

### What the platform learned

Each item is code with an eval, not a note in a wiki. All three were built the morning after ONODE-88, measured
against its real artifacts.

- **The impact on other cards is now named at the design, before the merge** (`b263a7a`). This extends the gate
  `contract.delivered_rows_affected`.
  - When a contract transforms a response field that already ships (masked, redacted, rounded, no longer…),
    Prometheus's save is refused until every delivered row reading that field in that answer is declared.
  - Re-worded descriptions are the norm, so wording alone never counts. Only a transformation word that no delivered
    description of the field carries does.
  - Measured on the 39 delivered ONODE contracts, it flags **only ONODE-88**.
  - Against QA main as it stood before ONODE-88, it names **the 10 rows that went red, plus ONODE-12 TC-004**. That
    row's CSV also expects the clear plate; its script simply never asserted it.
  - With this gate, round 1 would have amended them in the same PR as the code, and main would never have been red.
- **"One behaviour" needs evidence from the code, not the contract alone** (`b263a7a`). For SAME CHANGE to apply, the
  card's merged source must give the field a value, as ONODE-88's one added line does: `plate: maskTxnId(row.plate)`.
  `plate` appears in almost every contract of this project, so without this check ONODE-86's SQL could have
  "explained" a plate red.
- **The learning memory is measured** (`761334f`).
  - When a round meets the same refusal a second time, the agent is shown how earlier rounds got past it. This is
    REM's just-in-time recall (arXiv 2610.27377). A fix is shown only if its round finished well, and it is shared
    across projects once it has helped elsewhere (S-Code, arXiv 2612.07455).
  - On ONODE-88, Athena hit *"Covers only unit ids"* twice. The recall showed how ONODE-78 and ONODE-72 had fixed
    it, and her next save was accepted: **helped**.
  - The bar it must beat comes from the record before REM. After a second refusal of the same rule, the next try
    passed **26%** of the time (42 of 159); for that rule alone, 4 of 15.
  - `python -m core.worked --recall ONODE` prints the running numbers: opened, shown, empty (the agent struggled and
    the record had nothing), helped, missed.

What ONODE-88 shows is not that agents are right the first time. A wrong turn ends at a check that says exactly
why, and the next card meets that check earlier.

- Hephaestus would not edit a delivered test to get green. He reported the contradiction and stopped.
- The red regression was not waved through as "the environment".
- A security fix was not called done until the attacker's own steps stopped working.

---

## Running it

```bash
pip install -r requirements.txt
docker-compose -f docker-compose.knowledge.yml up -d          # PostgreSQL

python run_fullchain.py ONODE-88                               # the whole chain for one card
python run_fullchain.py ONODE-88 design.requested --why "…"    # a revision a person asks for

python run_hephaestus.py "Implement ONODE-88"                  # one agent on its own
python run_ares.py ONODE-88                                    # red-team a card's QA deployment
python -m tools.replay_finding SEC-ONODE-86-1                  # replay a finding, no LLM
python -m core.worked --recall ONODE                           # REM's numbers
```

Models, endpoints and per-agent settings come from `.env` (`<AGENT>_MODEL`, `<AGENT>_BASE_URL`, …). A project declares
itself to Olympus from its own repo, in `.olympus/project.json`: stack, apps, deploy, CI, security policy, test
layers. Its contracts, design system and team steering live next to its code, in `.olympus/`.

## Where to read more

- [`CLAUDE.md`](CLAUDE.md) — the engineering record: every subsystem, every guardrail and the incident it came from.
- [`docs/TEAM_ADOPTION.md`](docs/TEAM_ADOPTION.md) — how a team adapts Olympus from its own repo: invariants, guardrail
  policy, steering, the card.
- `evals/` — one eval per guardrail. The ONODE-88 ones: `test_same_change.py`, `test_recall.py`.
- `evals/incidents/` — the incidents behind the rules.
- `python -m tools.aidlc_map` — the team and its event flow, rendered from the role files.
