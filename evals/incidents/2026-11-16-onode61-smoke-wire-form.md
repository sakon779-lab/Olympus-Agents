---
date: 2026-11-16
title: ONODE-61's deploy read as failed because the smoke posted the example's description of the request
cards: [ONODE-61]
replay: evals/test_hermes_smoke_pick.py
guardrails:
  - deploy.gates
---

# What happened

ONODE-61 makes `application/*+json` parse as JSON. Its worked examples state the request on the
wire — `{"content_type": "application/vnd.api+json", "raw_body": "{\"vehicle\": \"car\", …}"}` —
because the content type and the exact text ARE the input (ONODE-46 wrote its examples the same
way, but every one of them was an error, so the smoke never sent one). Hermes's smoke took the
first happy example and posted that dict itself as a JSON body. The app, healthy and carrying the
fix, answered 400 "vehicle is required". The deploy was recorded as failed, the card got a red
comment, and the chain stopped before QA. The LLM diagnosis blamed a docker service named 'api'.

# What changed

`_raw_request`: an example carrying a `raw_body` text (with or without `content_type`) is sent as
that text under that Content-Type, unless the contract's `request` declares those as real fields.

# How it is replayed

`evals/test_hermes_smoke_pick.py`, last section.

# What it did not settle

The smoke's diagnosis has now twice named a docker service 'api' that does not exist (ONODE-6,
ONODE-61) for a 400 the app answered correctly. It reads container logs it cannot interpret.
