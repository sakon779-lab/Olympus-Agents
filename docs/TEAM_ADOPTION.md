# Adopting Olympus in your team

Olympus is an AI-driven development lifecycle: agents take a card from requirement to a merged,
deployed, tested and red-teamed change, and the platform gets stricter from every incident
(incident → rule → replay eval). Every team meets work Olympus has never seen — other business
rules, a lighter or heavier process, another stack. **You adapt Olympus from your own repo. You
never need to edit Olympus to do it.**

## The four layers

| Layer | Who owns it | Where it lives | Can a team change it? |
|---|---|---|---|
| Platform invariants | Olympus | `core/policy.INVARIANTS` | No |
| Default guardrails | Olympus | `core/guardrails.py`, declared per role in `agents/<agent>/role.md` | Yes — enforce / advisory / off, per project |
| Team steering | your team | your project repo, `.olympus/steering/*.md` | Yes — it is yours |
| The card | the card's author | the card and its design contract | Yes, card by card |

**Platform invariants** protect things outside the card: spending (`runtime.token_cap`), the
tools a role may use (`runtime.role_tools`), main (`tool.no_push_protected`), the machine
(`tool.dangerous_command`), a person's say over changed screenshots
(`tool.visual_baseline_immutable`) and security evidence (`security.close_requires_replay`,
`security.dismiss_not_reachable`). A project cannot switch them off. If it tries, Olympus logs a
warning and keeps them on.

**Default guardrails** are checks in code, so they bite instead of only advising the model. Each
one has an id. `python -m tools.aidlc_map` lists them, and `--incidents` shows which incident each
one came from.

## Relax a guardrail for your project

Put this in your project repo's `.olympus/project.json`:

```json
{
  "policy": {
    "revision.*": "advisory",
    "contract.rules_are_behaviours": "off",
    "loop.repeat_call": "enforce"
  }
}
```

- `enforce` means the rule refuses. This is the default for every rule.
- `advisory` means the agent reads the finding as a note, and the work goes on.
- `off` means the rule does not run for this project.
- A key ending in `*` covers every id with that prefix. An exact id wins over its group.
- On one machine, `OLYMPUS_POLICY_<ID>` overrides the project setting. The id is upper-case with
  `.` and `-` turned into `_`, for example `OLYMPUS_POLICY_REVISION_IDS_STABLE=off`. Use it as an
  emergency switch, not as configuration.

Test strictness has its own older keys under `"testing"`: `tdd`, `obligations` and `covers`
(see `core/test_obligations.policy`).

## Tell the agents how your team works

Write steering files in your project repo. Every agent's prompt includes them:

```
.olympus/steering/all.md         every agent reads this
.olympus/steering/prometheus.md  only the designer
.olympus/steering/athena.md      only the test designer
.olympus/steering/<agent>.md     any agent, by its lower-case name
```

Put what Olympus cannot know into steering: your business vocabulary, your domain's rules, your
naming and language conventions, and the things a reviewer in your team always asks for.

Steering is **advice**. Where it contradicts a general rule, your team's version wins, unless a
guardrail refuses. If you need a rule **enforced**, it has to be a guardrail. Open an issue or a
PR on Olympus with the incident that needs it.

Each file is cut at `STEERING_MAX_CHARS` (6000 characters by default), and the cut is marked.
Keep steering short, because it costs tokens on every call.

## Your brand

Iris, the UX/UI designer, takes the project's look from `.olympus/design/brand.md` in your repo. Write
it in plain markdown. Include your primary colour on a line such as `Primary: #c2410c`, and add your
logo colours, who uses the product, your voice, and what to avoid.

- The first UI card builds the whole colour system from that primary colour (`derive_palette`) and
  writes it to `.olympus/design/tokens.css` + `design.md`. Every later card inherits that system.
- The save refuses an accent whose hue differs from your primary colour (`artifact.design_rationale`).
- With no brand.md, Iris proposes a brand in design.md's Brand section: who uses it, three
  personality words, and the seed colour and why. You replace it with a PR to tokens.css and design.md
  whenever you like.

## Your own models

`.env`:

```
<AGENT>_MODEL=...               which model an agent uses
MODEL_LIMITS={"acme-coder": [200000, 16384]}   context window and max output, per model prefix
<AGENT>_NUM_CTX=...             a deliberate cap below the model's window
```

The history budget follows the model's window. An unknown model falls back to the global
`NUM_CTX` and is never guessed.

## What already adapts on its own

- **Stack.** `.olympus/project.json` `"stack"` / `"apps"` / `"toolchain"` set the language, the
  test runner and the gates (see CLAUDE.md, "Stack toolchain").
- **Gates and CI.** These come from `.olympus/gates.json` and `"ci"`.
- **Deploy environments, security targets and visual regression.** These come from `.olympus/*.json`.

## Prior art this follows

- AWS's own **AI-DLC** keeps its workflow as rule files in the repo, and teams edit them
  ([open-sourced workflows](https://aws.amazon.com/blogs/devops/open-sourcing-adaptive-workflows-for-ai-driven-development-life-cycle-ai-dlc)).
- **Kiro** loads steering files from the workspace and lets them override global ones.
- **GitHub Spec Kit** keeps a project "constitution" that every agent session reads.
- Policy-as-code tools for agents grade each policy as enforced or advisory.

Olympus combines these. A rule is code, so it is checked instead of hoped for. A team decides how
hard each rule bites, and adds its own words, from its own repo.
