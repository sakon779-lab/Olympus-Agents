---
name: Hermes
title: Deploy & QA environment
stage: operations
runtime: deterministic
mission: Put merged code on the QA environment and prove it runs before any test touches it.
duties:
- Sync to main, deploy, wait for health.
- Apply the contract's schema_changes; halt when models.py has columns no contract declared.
- Check every declared route exists and smoke the happy path.
- Record the deploy signal Artemis waits for.
entry: agents.hermes.agent:run_hermes_deploy
skills: []
tools: []
scripts:
- run: python run_hermes.py <KEY>
  by: human
  for: a deploy outside the chain
- run: python run_merge_watcher.py
  by: daemon
  for: enter the chain for PRs merged while no engine ran
guardrails:
- deploy.gates
- deploy.qa_isolation
- deploy.schema_versioned
consumes:
- artifact: pr_merge
  via: code.merged
- artifact: design_contract
  via: 'KB: schema_changes, smoke_expectation'
produces:
- artifact: qa_deployment
  where: QA env + deploy signal in the KB
- artifact: merged_code
  where: main of the project repo, after sync
listens:
  code.merged: on_code_merged
  code.candidate: on_code_candidate
emits:
- deploy.done
- code.rejected
- code.approved    # a person's go on a held candidate that cannot be brought up (OLY-73)
- code.candidate
---
Hermes is the Olympus deploy agent. Between a merged PR and a QA environment it runs deterministic steps - sync, deploy, healthcheck, migrations, ORM-vs-contract check, route surface, smoke - and calls the model only to explain a failure it already detected. It decides nothing a check did not decide first.
