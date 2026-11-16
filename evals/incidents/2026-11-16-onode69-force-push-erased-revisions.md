# 2026-11-16 — ONODE-69: a force push erased the designer's contract revisions from the card's branch

## What happened

ONODE-69's design contract was revised five times during the evening (each revision declaring more
delivered tests in `modifies.unit_tests`, see `2026-11-16-onode69-contract-vs-delivered-tests.md`).
Every revision was committed and pushed by Prometheus onto the card's branch
`feature/ONODE-69-hephaestus-design`, published to the KB, and approved at gate 1.

None of them is on main. The merged PR (#85) carries, for `.olympus/contracts/ONODE-69.json`, only
Prometheus's first two commits (19:19, 19:20): ten business rules, no `modifies`. The code that
merged implements the LATEST contract. After the merge:

- `contract_from_git("ONODE-69")` serves the first draft (git wins over the KB copy by design);
- the delivered CSV on QA main cites B11, B12, B13 — ids only the later revisions have — and gate 2
  refused it twice with identical gaps: "Covers cites ['B11'], which this card's contract does not
  have", stopping the card for a person;
- the drift check reported "differs from the published ONODE-69-DESIGN record (sections:
  ['modifies'])" and served the file.

## Root cause

The card's branch is shared by two clones. Prometheus's side was written for that
(`commit_and_push_paths`: "a non-fast-forward push is rebased, never forced — the branch is shared
with Hephaestus, whose commits must survive a design revision"). The developer's side was not:

1. `git_setup_workspace`, resuming a clone that is already on the branch, logged "skipping branch
   reset" and took nothing from `origin/<branch>`. The developer worked from a stale contract file
   (he said so: "the JSON I read has B4/B5/X3/X5" while the gates named B11/B12).
2. `git_push`, on a non-fast-forward, ran `git push -f`. The comment called it "Handle
   Non-Fast-Forward (Force Push)". Nothing in Olympus rewrites a pushed branch — catching up with
   main is a merge — so a non-fast-forward can only mean origin holds somebody else's commits.

One truth ("this branch is shared") kept in two places, and the second never followed.

## What changed

- `core/tools/git_ops._merge_remote_branch` — fetch `origin/<branch>`, merge what the clone lacks;
  a conflict aborts the merge and names the files.
- `git_setup_workspace` runs it for every resumed branch and says in its brief whose commits came
  and to read the contract again.
- `git_push` never forces: a non-fast-forward merges origin's commits and pushes again; commits
  that conflict fail the push ("NOTHING was pushed and nothing on origin was overwritten"). Only a
  person's `OLYMPUS_FRESH_START=1` discards what is on origin.
- Registered as `tool.push_never_overwrites` for Hephaestus, Athena and Artemis, and a PLATFORM
  INVARIANT (`core/policy.INVARIANTS`): a project cannot turn it off.

## Guardrails / evals

`evals/test_workspace_resume.py` §10, real git against a temp remote: a resumed clone takes the
designer's commit and is told; a non-fast-forward push merges and keeps both sides on origin; a
conflicting push fails, leaves origin and the clone as they were; a fresh start still forces.

## Repair of ONODE-69

The latest published contract (Prometheus's commit `8d1a253`, 20:29) was restored to `olympus-node-demo` main by an
infra PR (#86, the two files byte-identical to that commit), so git, the KB and the delivered CSV agree again.

## Did earlier cards lose a revision the same way?

No sign of it. A revision is published to the KB right after its push, so a revision erased from
the branch leaves the KB record different from the file on main - which is how this one showed
("differs from the published ONODE-69-DESIGN record"). `python -m tools.check_contract_drift`, run
after the repair, reads 80 contracts, 0 drift. That rules out a lost revision for the other cards
unless a KB record was re-published from the file afterwards, which nothing does automatically.
