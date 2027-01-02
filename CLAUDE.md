# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Olympus-Agents is a multi-agent AI system where LLM agents automate software development workflows end-to-end: from Jira ticket ingestion through code implementation, test case design, and test execution.

**Models (checked 22 Oct 2026 — verify against `.env` before trusting this paragraph).** Every agent now talks to the **DeepSeek API**, not Ollama: `deepseek-v4-flash` for Themis/Apollo/Hephaestus/Athena/Artemis, `deepseek-reasoner` for Prometheus. The RunPod endpoint this file used to name is gone — it answers 404. Ollama remains on localhost for **embeddings only**. **VLM (images → UI contract, `core/vlm_client.py`) is DeepSeek too since 5 Nov 2026:** `deepseek-flash` carries vision at text prices (≤384 tokens/image); the old local `qwen2.5vl:7b` default had never been pulled on this machine, so every image read returned "" silently. A/B against PLRS-97/98/99's real mockups read every label, 6-row table and number correctly; its one weakness is Thai ช↔ซ. Hephaestus ran on `deepseek-reasoner` until 20 Oct, when it turned out to emit its own tool-call markup instead of the action JSON the loop parses, and a whole round produced nothing; `tools/check_agent_protocol.py` exists because of that, with its limits written into it.

**Where Olympus lives (11 Nov 2026).** Olympus's own cards are Jira project **OLY** — 46 moved out of SCRUM
(SCRUM-11..21, 23, 27, 31..35, 39..66; the epic SCRUM-32 is OLY-1; Jira redirects the old keys). **SCRUM is the
payment POC alone**: epic SCRUM-6, plus SCRUM-24..30/36, the demo features the agents built in the payment repo
(their suites `tests/payment_service/SCRUM-*.robot` stay valid). Olympus's Postgres is database **`olympus`**
(it was `payment_poc`, named after the POC, though every table was Olympus's; `payment_poc` was dropped on 13 Nov
2026, dump in `logs/kb_backups/pg_payment_poc_20261113.dump`). Olympus's code is registered for KB code sync (`DEV_REPO_URL_OLY`, `CODESYNC_EPIC_OLY=OLY-1`, Apollo's
clone `D:\WorkSpace\Olympus-Agents_Apollo`). `DEV_REPO_URL_OLY` also means a chain run on an OLY card would put
Hephaestus in this repo — nothing triggers that automatically; start one only on purpose.

## Running Agents

Each agent has a dedicated runner script. **Must set `CURRENT_AGENT_NAME` before importing agent logic** — the runner scripts do this automatically.

```bash
# Run agent directly with a task
python run_hephaestus.py "Implement SCRUM-26"
python run_athena.py "Design test cases for SCRUM-26"
python run_artemis.py "Run regression suite"
python run_apollo.py  # sync/query mode

# Start infrastructure (PostgreSQL)
docker-compose -f docker-compose.knowledge.yml up -d

# Install dependencies
pip install -r requirements.txt
```

MCP servers are launched by the MCP host (Claude Desktop / Claude Code) — not run manually. Each `mcp_servers/server_*.py` is a FastMCP server.

## Architecture

### Pipeline Flow

```
Jira Ticket → Apollo (sync → Neo4j: graph + vectors)
                  ↓
      Hephaestus ─────────────── Athena      (parallel)
   code → commit → PR      test_design.csv
         ↓                       ↓
   User reviews PR          [gate 1 ready]
         ↓
   [Deploy Agent] (future) → deploy QA env
         ↓  signal           ↓ csv
              └──── Artemis (Robot Framework tests)
```

- **Hephaestus + Athena** run in parallel after Apollo syncs requirements
- **Artemis** requires two gates: `test_design.csv` from Athena + deploy signal
- **Apollo** is always-available middleware — agents query it instead of hitting Jira/DB directly

### Agent Roles

| Agent | File | Role | max_steps |
|-------|------|------|-----------|
| Apollo | `agents/apollo/agent.py` | Sync Jira → Neo4j/Vector, answer queries | 15 |
| Athena | `agents/athena/agent.py` | Test case design → CSV | 25 |
| Artemis | `agents/artemis/agent.py` | Robot Framework test execution | 50 |
| Hephaestus | `agents/hephaestus/agent.py` | Developer (stack from the repo): code → commit → push → PR | 75 |
| Ares | `agents/ares/agent.py` | Red team: attacks a card's QA deployment, records only replayable findings | 60 |
| Aegis | `agents/aegis/agent.py` | Blue team: triages findings, designs layered defenses as fix cards, closes on a CLOSED replay | 30 |

### Core Infrastructure (`core/`)

- **`config.py`** — Pydantic-settings. Thread-safe `CURRENT_AGENT_NAME` via `threading.local`. `get_model_for(agent_name)` resolves per-agent model from env. `TARGET_REPO_URL` auto-selects dev vs QA repo based on agent identity. `AGENT_WORKSPACE` = `~/WorkSpace/{RepoName}_{AgentName}`.
- **`llm_client.py`** — `query_qwen(messages, model=...)` streams from Ollama `/api/chat` (64k ctx). `get_text_embedding(text)` uses local Ollama for embeddings.
- **`network_fix.py`** — Import-side-effect module. Patches `requests.Session` globally: forces IPv4, injects Chrome headers for external requests, controls SSL verify via `DISABLE_SSL_VERIFY` env var. **Must be imported before any HTTP call.**
  **A connection the far end reset is asked again (17 Nov 2026).** For hours about every other connection to
  Jira's CDN and to github.com was reset: Hermes's `git fetch` died on one and a merged card's deploy "failed", the
  status sync skipped four projects and said ok, every KB round took 20–30 min and came out UNSTABLE. Now every
  `requests.Session` retries `https://` GET/HEAD/OPTIONS on a reset (`HTTP_RESET_RETRIES` 3; a POST is never
  retried, plain-http local stacks are untouched — a reset there is something the red team and QA must see), and
  `git_ops.run_git_cmd` retries a TRANSPORT failure of a command that talks to the remote (`transport_failure`,
  `GIT_NET_RETRIES` 3; auth, non-fast-forward and a missing ref are answers, never retried; `check=False` too).
  `git_ops.fetch_origin` is the one way to refresh refs — nine places had their own `subprocess` fetch.
  `evals/test_network_retry.py`.
  **The LLM path is covered too (12 Dec 2026).** Every live agent call halted on OpenAIConnectionError: DeepSeek's
  TLS handshake answered 15/15 over IPv4 and 4/15 over IPv6, and the LangChain path's openai SDK uses its OWN httpx
  fork (`httpx2`), which network_fix's IPv4 preference never reached. `ChatOpenAI` now gets one IPv4-only client
  (`llm_langchain._ipv4_client`, `LLM_IPV4=0` off; the transport comes from the SDK's own package — an httpx one
  asserts inside httpx2), and a call whose connection broke BEFORE the request was sent (TCP connect, TLS
  handshake: `llm_client.never_sent` — httpx* `ConnectError`/`ConnectTimeout`, or a requests error raised inside
  `do_handshake`/`_new_conn`) is asked again `LLM_CONNECT_RETRIES` (3) times, 2/4/8 s, on all three hosted paths
  (native, LangChain streamed, LangChain native tools). A failure after the request went out, or after a chunk
  arrived, is never re-sent there (it may be billed). Live after: 10/10 calls, no retry needed; before: 0/6.
  `evals/test_llm_connect_retry.py` (real resetting sockets).
- **`agent_context.py`** — `threading.local` storage for agent name. Set via `settings.CURRENT_AGENT_NAME = "X"`.
- **`parser.py`** — `extract_all_jsons(text)` scans LLM output for `{"action": ...}` objects. `sanitize_json_input(raw)` strips markdown fences and fixes Python-dict-style JSON.
- **`utils.py`** — `DualLogger`: writes stdout to terminal + log file simultaneously.
- **`core/tools/git_ops.py`** — `git_setup_workspace` **resumes** the newest prior `feature/<KEY>-<agent>-*` branch on origin that is still ahead of the base (same branch name, so the open PR keeps updating) and returns a `♻️ RESUMED` brief listing its commits and files; a branch at 0 ahead or deleted on origin is ignored. Only a human discards that work, via `OLYMPUS_FRESH_START=1`. Added 1 Nov 2026 because every round's job_id named a new branch, so a "revision on the SAME branch" started from main (`evals/test_workspace_resume.py`). Auth embeds the token **in the remote URL** (`_get_auth_url`), and `git_setup_workspace` actively clears any leftover `http.extraheader` (git_ops.py:174). `_redact()` replaces the configured token with `***` in log and error output — verified 22 Oct 2026 against real `git remote -v` output and a real git 403 message.
  **The card's branch is shared, and nothing is forced over it (16 Nov 2026, `tool.push_never_overwrites`, a
  platform invariant).** `git_push` used to `git push -f` on a non-fast-forward, and a resumed clone already on its
  branch took nothing from `origin/<branch>`: ONODE-69's designer pushed five contract revisions to the branch, the
  developer's pushes erased every one, and PR #85 merged the contract's FIRST draft over the latest (gate 2 then
  refused the delivered CSV for citing ids "this card's contract does not have"). Now `_merge_remote_branch` brings
  origin's commits in at every resume (the brief says whose and to read the contract again) and at a non-fast-forward
  push; conflicting commits fail the push and stay on origin; only a person's `OLYMPUS_FRESH_START=1` forces.
  `evals/test_workspace_resume.py` §10, `evals/incidents/2026-11-16-onode69-force-push-erased-revisions.md`.
  ⚠️ **The token therefore sits in plaintext in every agent workspace's `.git/config`** (7 of 7 on this machine) and appears in `git remote -v` and git's error text. Those files are local and never committed, and the log path is covered. This entry used to claim the opposite — "Auth via `git config http.extraheader` (token never embedded in URL)" — which was true of an older approach the code abandoned without updating this line. Documentation that is wrong about where a secret lives is worse than silence: a reader protects the wrong thing.
  **Do not "fix" this back to `-c http.extraheader`.** That was the original approach and it failed *silently* on Windows, where passing the flag through a `shell=True` subprocess breaks on quoting (d4870ca, 20 May 2026). A stricter option that does not repeat that mistake is writing the header into `.git/config` once with `git config --local`, or an OS credential helper — either needs testing on Windows first.

### MCP Servers (`mcp_servers/`)

Each server (`server_apollo.py`, `server_athena.py`, `server_artemis.py`, `server_hephaestus.py`) follows the same pattern:
- **FastMCP** server exposing async tools (`*_async`, `check_*_status`, `cancel_*`)
- In-memory `JOBS` dict + `JOBS_LOCK` (`threading.Lock`) for thread-safe job tracking
- `JOB_TTL_SECONDS = 3600` — completed/failed/cancelled jobs are pruned
- Cancel via per-job `threading.Event` (`cancel_event`)
- All stdout is redirected to stderr to keep MCP stdio clean
- **Every job runs in a fresh process (since 2 Nov 2026)** — `mcp_servers/job_process.py` spawns
  `python mcp_servers/job_child.py <spec>`, which sets the agent identity, tags the run from the task
  and imports the target from disk at that moment. **A change to agents/, skills, guardrails or core/
  reaches the next MCP job with no restart**; only editing a `server_*.py` file still needs one.
  Cancel kills the child's whole process tree (pytest, robot, git) and its checkpoint still resumes;
  the child's stdin is DEVNULL (the server's stdin is the protocol pipe). Apollo's `consult_*` tools
  stay in-process on purpose (they need the reranker warm and answer immediately); its async sync
  jobs moved. Where to look for a job: `logs/mcp_jobs/<agent>_<job>.out` (everything the process
  printed, crashes included), `logs/<agent>/…<job>.log` (the agent's turn log), `logs/history/*.jsonl`
  (every LLM call in full, replayable), `logs/checkpoints/<agent>.sqlite` (state after every turn) —
  `check_*_status` prints the first two. `evals/test_mcp_job_process.py`.

### Knowledge Base

- **Neo4j** — the single store for BOTH graph (requirements/code relationships) AND vectors. Semantic search runs on node embeddings via `db.index.vector.queryNodes` (Ticket chunks, code chunks) or `vector.similarity.cosine` (test cases, Robot Framework keywords). ChromaDB was fully removed (2026-07-22) — one vector store, no second embedding path to keep in sync.
- **PostgreSQL** — relational store (payment domain data), managed via docker-compose
- Embeddings: **`bge-m3`** (1024 dims, multilingual Thai/English) on local Ollama (`OLLAMA_LOCAL_URL`), via `get_text_embedding()`. SCRUM-44 moved the whole graph off `nomic-embed-text` (768 dims) after an A/B on real questions scored nomic 1/5 top-1 against bge-m3's 4/5, improving in **both** languages. Two things to know before changing it: every stored vector is 1024 dims, so a different model silently queries an index it does not match; and ollama truncates `/api/embed` input at **2048 tokens** no matter what `num_ctx` says — measured 18 Sep 2026 against per-request options, a Modelfile PARAMETER and `OLLAMA_CONTEXT_LENGTH`, all ignored (ollama #7741, #9519). `"truncate": false` turns that silent cut into a 400.
- **A project's KB starts from its epic (user, 12 Nov 2026, `core/project_epic.py`).** Every card is a child of the
  project's epic, the project's code BELONGS_TO the epic (`code_epic`: `CODESYNC_EPIC_<P>` → the single Epic in the KB →
  None with a reason — never a card), and a card reaches code only through IMPLEMENTS. ONODE had no epic: its 782
  CodeNodes belonged to up to 21 Story cards each (the merged card / newest design), so the exact-match read Design
  subtasks and the AI mapper guessed the rest; 17 OLY cards hung outside OLY-1. Now `validate_epic_key` refuses a
  non-Epic, the AI mapper is offered only the epic's cards (it was "same key prefix"), every IMPLEMENTS edge carries
  `source` = `exact` | `semantic`, Aegis's fix card inherits the epic, and `check_kb_coverage` reports `code bound to a
  non-epic` and `card outside its epic`. `python -m tools.put_cards_under_epic <P> [--epic K | --create-epic "…"]
  [--apply]` fixes a project (Jira parents, KB re-sync, code re-bound, exact backfill); `python -m
  tools.audit_implements [--label] [--prune-overfire P,…] [--prune-semantic P,…]` measures and prunes links with a
  backup. A sample of OLY's AI-mapped links was half wrong. `evals/test_project_epic.py`.
- **Code → card links say where they came from (12 Nov 2026, `r.source` on every IMPLEMENTS).** `exact` = the card's
  text names the code (`match_code_identifiers`; a name's ambiguity is counted over the WHOLE epic — counted over
  the subset a sync held, `main` with 35 definitions looked unique); `commit` = `git blame` on the code as it stands,
  each line credited to the card its commit SUBJECT declares (`Type(KEY): …`, `KEY: …`, trailing `(KEY)`; merges,
  commits over 50 files and a ≤2-line touch-up of a 10-line node credit nobody; a moved key resolves through Jira,
  cached in `logs/jira_key_moves.json`; `core/commit_links.py`); `semantic` = the AI mapper's guess, made only for
  nodes neither can place, and dropped when evidence arrives. Precedence exact > commit > semantic. The pipeline
  runs exact → commit → AI; `python -m tools.link_from_commits <P|all> [--sample N] [--apply]` backfills from
  history. Samples: ONODE 24/25 commit links right (the user's memory: commit messages tell the card — the KB had
  never read them). **Every Olympus commit carries an OLY key** in its subject (user, 12 Nov 2026) — a commit
  without one leaves its code to the AI's guess. `evals/test_commit_links.py`.
- **A project that ends leaves the KB (13 Nov 2026, `KB_RETIRED_PROJECTS`).** `core.project_epic.retired_projects()`:
  the Jira sweep (`updated >= -Nh` reads EVERY project) excludes them, the merge autosync and the status sync skip
  them. SOB2 ended 13 Nov 2026 (user: "SOB2 clear ออกเลย ทุกที่"): 5,332 graph nodes (39 tickets, 2,181 CodeNodes +
  their chunks), 39 `jira_knowledge` rows, its `.env` registration and the three agent clones removed; backups
  `logs/kb_backups/kb_SOB2_20261113.json` + `pg_jira_knowledge_SOB2_20261113.csv`. `agent_token_usage` keeps its
  rows — money spent is Olympus's ledger. Comments that cite SOB2 incidents stay: they say why a rule exists.
- **No Ticket no Jira card matches (11 Nov 2026).** `MERGE (t:Ticket {id})` creates a missing ticket, so every writer
  that can create one checks the key first (`core/card_keys.py`: sync_test_pipeline, media_ingest, sync_code_pipeline),
  `evals/run_athena_eval.py` stubs the KB write (it had put SCRUM-DEMO-1's 20 TestCases into the real graph), and
  `tools/check_kb_coverage` reports a `placeholder Ticket` (no summary + Jira 404 or not a key) and a `Ticket not
  synced` (Jira has it, the graph only its id) every round; `python -m tools.prune_placeholder_tickets [--apply]`
  removes the junk with what hangs off it, backing up first. `evals/test_placeholder_tickets.py`.
- Robot Framework keyword search (Artemis): `knowledge_base/vector_store.py` stores `:RobotKeyword` nodes in Neo4j; re-populate with `python tools/robot_ingestor.py`
- **Media attachments (since 5 Nov 2026, `core/media_ingest.py`).** The KB stores TEXT + a pointer, never
  the file (a picture's vector in the bge-m3 index would match nothing). Every image / audio / video on a
  card becomes chunks of the ticket (image = the VLM's UI contract as before; audio = whisper transcript
  with `[mm:ss–mm:ss]` stamps; video = transcript + one keyframe every `MEDIA_KEYFRAME_S` s, capped at
  `MEDIA_MAX_KEYFRAMES`, read by the same VLM, merged into one timeline), one chunk per `MEDIA_CHUNK_S`
  window with a `🔗 Reference …#t=<s>`, plus an `(:Asset {id: sha256})-[:ATTACHED_TO]->(:Ticket)` node
  AND a Postgres `kb_assets` row (kind, uri, model, extracted text). Same file + same model = no second
  extraction. faster-whisper on the local GPU (`WHISPER_MODEL` medium — Thai needs medium+), ffmpeg/ffprobe
  on PATH; both fail-open with a warning in the sync result. Caps `MEDIA_MAX_MB` / `MEDIA_MAX_PER_TICKET`
  (audio/video) next to the image caps. `evals/test_media_ingest.py`, `evals/test_vlm_ingest.py`.
- **The GPU belongs to the embeddings and Apollo's reranker (user, 5 Nov 2026).** Two bugs had taken it:
  (1) `EMBEDDING_NUM_GPU` was read with `os.getenv`, which never sees `.env` in a plain process (only
  pydantic does) — so every embedding outside an MCP server ran with `num_gpu=0` on the CPU (2.9 s vs
  0.03 s warm); it is a `Settings` field now, and the embed call sends `keep_alive=-1` so bge-m3 is
  never re-placed on a full card. (2) every process that touched `search_knowledge_graph` loaded its
  own 1.1 GB reranker on the card (2 Apollo servers + kb_sync + Ares + the chain = full). Under
  `RERANKER_DEVICE=auto` only the reranker OWNER — `server_apollo.py`, `OLYMPUS_RERANKER_OWNER=1` —
  goes to the GPU; everyone else reranks on CPU (seconds). And only ONE owner per machine (10 Nov 2026): the Claude app starts an Apollo server per conversation, so the first takes an OS file lock (`reranker.claim_gpu_slot`, `%TEMP%/olympus_reranker_gpu.lock`, released by the OS when it exits) and later servers rerank on CPU — two of them had held 2.2 GB while another session needed the card. **And the owner serves everyone (29 Nov 2026, user):** the GPU slot holder answers
  `POST /rerank` on `127.0.0.1:RERANKER_PORT` (8777; `reranker.serve()`, started by its warmup); every other process
  (`reranker._remote_scores`) asks it first and loads its own CPU copy only when no owner answers (then not again
  for 60 s) — the Jenkins KB-Sync probe round had held 2.6 GB of RAM for its own copy every two hours.
  `RERANKER_REMOTE=0` / `RERANKER_SERVE=0` turn either side off. An Apollo server that loses the slot loads NO copy
  (it asks the owner; the second server had held 3.3 GB), and the owner reads a local **fp16 copy** of the model
  (`%LOCALAPPDATA%\olympus\reranker-fp16`, `RERANKER_FP16_DIR`; written once on its first load, marked complete,
  dropped if it fails to load): the hub's fp32 file was read whole into RAM before the cast — 2,749 → 1,651 MB,
  scores identical. Most of what remains is torch/CUDA DLLs mapped in. Read `.env` values through `settings`,
  never `os.getenv` (`VLM_API_KEY` fell the same way that morning). `evals/test_reranker.py`.

- **A code sync asks each question once (16 Nov 2026).** A file sync summarised EVERY node of a touched file with
  an LLM call, and the card matcher asked again about every unlinked node whose path merely ended with the file's
  basename (ten `agent.py` answered for one) — a "none of these" left no trace. Apollo made 19,721 LLM calls that
  day (more output tokens than any other agent) and the daemon's code step passed its 1800 s limit six rounds in a
  row. Now `carry_unchanged` keeps the summary, vector and chunks of a node whose source is the same (line numbers
  follow); the matcher's question is fingerprinted on the node (`map_asked` = summary + cards offered) and asked
  again only when one of the two changes; a failed call returns `None` and is never remembered as a "no"; the file
  filter is the whole path. In `run_kb_sync` a step that times out is a failed STEP (exit 124) — the round goes on
  and the state names it. A full sync still re-derives everything on purpose. `evals/test_code_sync_asks_once.py`,
  `evals/incidents/2026-11-16-kb-sync-asks-again.md`.

- **The KB keeps published advisories, synced by delta (26 Nov 2026, OLY-48, `core/vuln_kb.py`).** A model knows
  the advisories of its training data only, and downloading the world's every round is out of the question (user).
  No LLM: every lockfile on the default branch of each registered project's Apollo clone + the QA repo
  (`git show`; package-lock v1–v3 with direct/transitive/dev, pinned pip lines — unpinned ones are named, never
  judged) → OSV's `<eco>/modified_id.csv` read from the top down to the last cursor (npm 44 + PyPI 9 changed in the
  24 h measured) → only an advisory that touches a package we ship makes OSV's own matcher (`/v1/querybatch`) be
  asked again, plus any package/version new to us → CISA KEV once a day when its catalogVersion moved. A quiet
  round = two feed reads, 3 s; the first round over 1,559 dependencies took ~3 min. Stored:
  `(:Advisory)-[:AFFECTS {kev, fixed}]->(:Dependency)-[:USED_BY {file, direct, dev}]->(:Repo)-[:BELONGS_TO]->(epic)`,
  `logs/security/vuln_state.json` (cursors, OSV's answers, exposures), `vuln_exposures.jsonl` (baseline / new /
  gone, once each). A feed that cannot be read keeps its cursor; a repo that cannot be read keeps its exposures
  (unknown is not fixed). `python -m tools.vuln_watch [--full | --show [REPO]]` (exit 0 nothing new · 3 new · 1
  could not read); `run_kb_sync` runs it as step `vuln`. Scope (user, 27 Nov): OUR development cycle only — checking
  someone else's URL was dropped (who owns a site cannot be shown); MVPIT is another session's — report only.
  **A branch may not bring a hole in** (27 Nov, `completion.no_new_vulnerable_deps`, Hephaestus's DoD): when the
  branch touches a lockfile, `vuln_kb.introduced` takes only the versions origin/main does not ship (the KB's own
  answers reused, the rest one querybatch) and `stops_branch` refuses a malicious package, a KEV entry, or
  ≥ `VULN_BLOCK_SEVERITY` (HIGH) in a dependency that ships — only when a fixed release exists; a dev tool's hole
  and one nobody fixed are printed, never blocking; OSV down never blocks. **A hole in what already ships becomes
  ONE fix card per package version** (27 Nov, `vuln_kb.fix_cards`, run by `vuln_watch` after each round; the user
  chose "card + chain on its own"): only for a NEW exposure (the baseline was a person's batch — OLY's 34 were
  upgraded by hand that day) — or one already on record that stops a branch only NOW (30 Dec 2026, OLY-63,
  `vuln_kb.why_now_blocking` → the round's `now_blocking`: a fixed release published, a CISA KEV listing, a severity
  that rose; said once, ledger event `blocking`, the card says why now; a person lowering the block line opens
  nothing) — before, a hole first seen with no fix was never "new" again (OLY's orjson 3.13.0: 1 CRITICAL + 2 HIGH,
  no fixed version on 30 Dec), only for projects in `VULN_CARD_PROJECTS` (.env: ONODE,OLY; MVPIT report only), and
  only what `stops_branch` would stop. No LLM: the card (made like the epic's newest card, labels security +
  dependency) names every hole, the fixed releases, `vuln_watch --show` as its Done-when and "no behaviour change,
  no acceptance obligation" as its scope — written to pass gate 0. Its chain starts on its own where the project's
  `security.auto_fix` admits the worst hole (KEV counts as critical; ONODE yes, OLY no — a chain on an OLY card
  puts Hephaestus in this repo, a person's decision); a later hole in the same version is a comment; holes gone
  from main are noted on the card. **Ares proves it on QA first** (27 Nov, user: "add Ares firing proof on QA";
  `tools/vuln_prove.py <CARD>`, started detached by the round): where the project's red team is not off, a QA
  target resolves and the hole is in what runs there (ONODE yes; OLY's red team is off), one red-team round in its
  own process is told the package version and the advisories (fenced — outsiders wrote them), asks Apollo which
  code uses the package and tries the advisory's requests; what it records has replayed (record_finding's gate) and
  is tied to the fix card (`fix_card`), so the bump passing QA replays it and closes it only on CLOSED. Not shown is
  said as "not shown reachable", never "safe" — the bump ships either way. **No proof for another app's lockfile**
  (14 Dec 2026, OLY-49): ONODE-80/82/83/84 each spent an Ares round on glob / cross-spawn / ws from
  `mobile/package-lock.json` (the Expo client's toolchain) that the api never loads — Ares said NOT REACHABLE in
  5–12 probes every time. `vuln_kb._has_qa` now asks which app holds the lockfile (`project_manifest.app_of_path`
  over `apps_roots`) and which app the QA target serves (`target_app`: an app with no URL of its own inherits the
  default app's — a mobile card's red team still attacks the api); another app's lockfile = no proof, the fix card
  as before. **Every row of `logs/security/rounds.jsonl` says its `kind`** (card | vuln-proof | nightly, set by
  `run_agent_process(kind=)` → `ARES_ROUND_KIND`): the proofs' 5–12 probes had been read as shallow card attacks. The proof holds the chain slot; the chain
  starts after it (a proof that never reports back in `VULN_PROOF_STALE_S` is called so and the card goes ahead).
  **One chain at a time is an OS lock now** (`core/chain_lock.py`):
  `run_fullchain.py` holds it for its life and refuses a second chain (exit 3, `CHAIN_ALLOW_PARALLEL=1` on
  purpose); a fix card whose chain could not start waits and starts on the next round. **Results are kept like a
  test run's** (27 Nov, user; `core/vuln_results.py`): every ROUND (deps, delta, asked, exposures by project and
  severity, new / gone, card actions, errors) → `logs/security/vuln_rounds.jsonl` + Postgres `vuln_rounds` +
  `(:VulnRound)`, and the current picture → Postgres `vuln_exposures` (rewritten each round); every PROOF (card,
  package version, advisories, outcome, findings, Ares's probes/steps, Ares's conclusion — its "NOT REACHABLE:"
  paragraph — and the log) → `vuln_proofs.jsonl` + Postgres `vuln_proofs` + `(:VulnProof)-[:FOR]->(:Ticket)`,
  `-[:TRIED]->(:Advisory)`, `-[:RECORDED]->(:SecurityFinding)`. `python -m core.vuln_results [P|KEY]` is the report;
  Grafana **Vulnerabilities** (`grafana/dashboards/vulnerabilities.json`) reads the tables, and Jenkins
  **Olympus-Vulnerabilities** (host node, started by every Olympus-KB-Sync round, `python -m tools.vuln_report`, no
  network) shows them as a JUnit page like the regression and perf jobs: one test per shipped package version with a
  hole (red = a branch would be stopped by it, skipped = told only or a report-only project like MVPIT), one green
  test per clean project, one per red-team proof (red = proven and not closed); UNSTABLE = something blocking in our
  projects; the report text is archived per build. `evals/test_vuln_watch.py` §11–14, `evals/test_jenkins_host.py`.

## Critical Patterns

### Content Detachment ("Reference Pattern")

LLM agents **cannot embed code directly in JSON** (breaks parser). The protocol:
1. LLM writes code in a markdown block
2. LLM outputs JSON with `"content": "LAST_CODE_BLOCK"` as literal string
3. The agent loop intercepts and substitutes the last code block into the JSON before executing

**Never bypass this** — writing raw code strings in JSON will corrupt the parser.

### Strict Atomicity

Agents process **one JSON action per turn**. The loop waits for the tool result before the next LLM call. Never batch multiple `{"action": ...}` objects in a single response.

### LLM client = LangChain by default (`core/llm_langchain.py`, since 1 Nov 2026)

`query_qwen` keeps its signature and contract (text in, text or `"Error: …"` out, usage through one writer, thinking printed but never returned, key/endpoint check before the network), but the call itself goes through LangChain `ChatOpenAI` (DeepSeek, OpenRouter, any OpenAI-compatible) or `ChatOllama`. Switch per `.env`: `LLM_CLIENT=native|langchain` globally, `<AGENT>_LLM_CLIENT` per agent; `native` is the untouched requests path in `core/llm_client.py` and the fallback if the httpx-based path misbehaves (`core/network_fix` does not cover httpx). This is step 1 of the LangChain move: the **protocol is unchanged** — agents still emit one `{"action": …}` JSON per turn with code detached in a markdown block. A/B before flipping the default: `python -m tools.ab_llm_client <Agent> --rounds N` (`evals/test_llm_langchain_client.py` for the contract, no network).

**The output cap reaches the host as `max_tokens` (2 Jan 2027, OLY-70).** langchain-openai sends a cap as `max_completion_tokens`; DeepSeek ignores that key and stops at 8192 (`finish_reason: length`), so `<AGENT>_NUM_PREDICT` above 8192 meant nothing on the LangChain path — found when DECO-86's mockup (Iris on her DeepSeek fallback, 32000) was cut mid-HTML at out=8192 six turns running. `_make_model` now puts `max_tokens` in `extra_body` for every host but api.openai.com. Every other agent is set to 8000, so nothing else changed. `evals/test_llm_langchain_client.py` §0b.

**A spent quota falls back (9 Nov 2026, ONODE-53).** `<AGENT>_FALLBACK_MODEL` (+ optional `_FALLBACK_BASE_URL`/`_API_KEY`/`_PROVIDER`/`_NUM_PREDICT`, else the global `LLM_*`): a 429/402 that says the quota or balance is spent (`llm_client.quota_spent`) re-sends the same call to it and keeps the agent there until the provider's own "retry in …" passes (1 h for a daily/billing cap without one). Before, the retry wrapper sent the call into the same 429 three times and the chain paused a day on Gemini's free tier (20 requests/day/model). Iris falls back to `deepseek-v4-flash`. A caller naming its own model is never re-routed. A 503/529 "high demand"/"overloaded" falls back too, for `OVERLOADED_S` (300 s) — never counted as a spent quota (2 Jan 2027: Iris's Gemini answered 503 three retries running right after DECO-86's ui was saved, and the round halted with DeepSeek unused). `evals/test_llm_fallback.py`.

**Step 2 — native tool-calling (built 2 Nov 2026, default OFF):** `<AGENT>_TOOL_MODE=native` makes the agent's turn pass `tools=` (`core/tool_schema.native_tools`) and `core/llm_langchain` calls `bind_tools(...).invoke(...)`; the provider's structured tool call is spoken back as ONE `{"action": …, "args": …}` text (`_as_action_text`, first call only), so the loop, parser, guardrail runner and recorder are unchanged. Schemas come from the code: `effective_tools(agent, stack)` (role + stack decide, NEVER_GRANT excluded) + `task_complete`, parameters from each tool's Python signature. Wired for **Apollo** and **Artemis** (6 Nov 2026: `ARTEMIS_TOOL_MODE=native`; the prompt swaps only its content-delivery section — the file rides in the call's `content`, no fenced block). Live A/B Apollo (`python -m tools.ab_tool_mode`, DeepSeek v4-flash, tools faked, 6 questions × 2 runs): both modes 6/6 finished with the same tool choices; native cost ~1.9× input tokens (schemas on every call, mostly cache hits) and a few extra calls on an open-ended Thai question. Live A/B Artemis (`python -m tools.ab_artemis_tool_mode`, ONODE-24's real CSV/config/fixtures, world faked, 2 rounds): text 2/2 · 43 calls · 4 wasted · 659k/12k tokens; native 2/2 · 45 calls · 3 wasted · 650k/15k — a 15 KB spec travelled inside `content` without incident, and NO reply was unparsable in either mode (the DSML translators in core/parser.py carried text mode). Equal cost, equal outcome — so **text stays the default**; native is the ready lever for an agent that keeps meeting new DSML shapes (Artemis lost three rounds to them in one week). Native is the lever for a model that emits its own markup or for small/local models; enabling it for Hephaestus/Artemis is wiring work (pass `tools=` in their turns + a prompt variant without the `LAST_CODE_BLOCK` rule + an A/B) — the loop already accepts inline `content` when the JSON parses (agent.py "AI ignored LAST_CODE_BLOCK rule" branch) and `_as_action_text` writes that JSON with `json.dumps`, so the reference pattern itself is not the blocker (checked 6 Nov; Artemis proves it — in native mode the pattern simply has nothing to fix). `evals/test_native_tools.py` (no network).

### Every agent loop = LangGraph graph (`core/loop_graph.py`, since 1 Nov 2026)

Apollo, Athena, Artemis, Prometheus and Hephaestus run their step loop as a LangGraph `StateGraph` — one node (`_turn`) per turn, checkpointed after every turn by `SqliteSaver` into `logs/checkpoints/<agent>.sqlite` (thread id = job id; `LOOP_CHECKPOINT=0` disables, `CHECKPOINT_DIR` relocates). Each agent keeps only its own `_STATE_KEYS` / `_initial_state` / `_turn`; the loop body is the old `for step` body lifted verbatim, its exits are `Done` (finished/determined → not resumable), `Halt` (LLM error → resumable) and `Next` (outer `continue`), and `core/loop_graph.run_loop` drives fresh/resume/refuse/tombstone for all of them. Resume with `run_<agent>_task(task, job_id=<old>, resume=True)`, `python run_<agent>.py "<task>" --resume <job_id>`, or the MCP tools' `resume_job_id`. Proven live on SOB2-12 (Hephaestus halted by the token cap at turn 7, resumed at turn 8). LangGraph is used **without** LangChain chat models — a turn calls `query_qwen` as before, so the parser, history recorder and token cap are unchanged (`evals/test_loop_graph_all.py`).

**A FINISHED round continues with a follow-up (since 5 Nov 2026).** `run_<agent>_task(task, job_id=<old>, resume=True, follow_up="<what changed>")`, `python run_<agent>.py "<task>" --resume <job> --say "<what changed>"`, MCP `resume_job_id` + `follow_up`. The thread reopens at its last turn: the whole history + ONE user message carrying the news (`loop_graph.follow_up_message`), stall counters reset (`CONTINUE_RESET`), budget = old step + `max_steps`. A plain `resume=True` on a finished job is still refused (its verdict stands). For that, a finished thread now keeps its LAST state in full (one checkpoint) instead of a verdict-only tombstone; jobs finished before 5 Nov have no history and cannot be continued. Why: ONODE-14's visual-regression round finished three times on repo problems outside Artemis's reach (Maestro's screenshot folder, then `.gitignore`); each fix meant a fresh job spending ten turns re-reading what the last one knew.

### Agent Identity Must Be Set First

```python
# In runner scripts — order matters
settings.CURRENT_AGENT_NAME = "Hephaestus"   # set before importing agent
from agents.hephaestus.agent import run_hephaestus_task
```

This determines `TARGET_REPO_URL`, `AGENT_WORKSPACE`, `get_model_for()`, and `is_qa_agent`.

### Role Files — `agents/<agent>/role.md` (ALL agents, since 1 Nov 2026)

One file per agent declares the whole chain the agent follows: **who it is → mission & duties → what it receives and delivers → its tools → its scripts → the guardrails (code) that refuse it → its wiring in the choreography**.

- **Frontmatter** (YAML): `name, title, stage` (AIDLC: inception / construction / operations / always-on), `runtime` (llm-loop / judge / deterministic), `mission, duties, entry, budget, skills, tools, scripts, guardrails, consumes, produces, listens, emits`.
- **Body** = the opening of the system prompt, verbatim (Themis: its principles). Under it the runtime renders a **role card** from the frontmatter — stage, mission, duties, receives/delivers and from/to whom, tools, and every guardrail rule — so the model knows its place in the team. `ROLE_CARD=0` gives back the exact pre-role-file prompt (proven byte-identical for all six prompts on 1 Nov).
- **Executed by code, not just written down:** `tools:` is enforced in every `execute_tool_dynamic` (`core/roles.refuse_undeclared_tool` — a tool in `TOOLS` but not granted is refused before it runs). Guardrail ids resolve in `core/guardrails.py` — 48 entries, each naming the function that enforces it and marker text that must be in that function's source.
- `evals/test_role_files.py` checks every link both ways against the code (tools == TOOLS, skills == files, guardrails == registry, every site + marker real, prompt opens with identity + card, listens/emits == CHOREOGRAPHY and the events its handlers really `make_event`, every artifact has a producer and a consumer, every script runnable, refusal really happens, Apollo no-action cap). Shown red on a dropped tool, a typo'd handler and a stale marker.
- `python -m tools.aidlc_map` renders the team and the event flow from the role files and reports findings. Its first run found that `testcsv.rejected` led nowhere (Athena was never asked to revise); that loop now exists (`MAX_TEST_REVISIONS`, `evals/test_testcsv_revision.py`). `--agent <Name>` prints one role card exactly as the model sees it.
- Adding an agent = a folder with `agent.py` + `role.md`; adding a guardrail = an entry in `core/guardrails.py` plus the id in the role(s) it names. The eval refuses either half alone.
- **Guardrails run FROM the role file (phase 2, 2 Nov 2026):** every agent's single tool dispatch is `run_tool(agent, action, args, execute_tool_dynamic, step=…, max_steps=…)` (`core/guard_runtime.py`). It runs, in role order, the `before_tool` / `after_tool` hooks of the guardrails the role declares **and** that apply to the active stack — drop an id from role.md and that hook no longer runs. Hooks live in `core/guard_hooks.py` and return `Block(message)` (the tool does not run), `Rewrite(output)` or `Note(text)`; per-run guard state is `ctx.state`, kept in the graph state as `guard_state` so it survives a resume. Moved so far: `runtime.role_tools` (all five), Artemis `completion.tests_must_pass` / `tool.no_csv_no_improvise` / `loop.lookup_cap`, Athena `loop.repeat_call`. Guards inside tools (write guards, git push) and loop-level caps stay where they are (`hooks={}`) — they already run at the only place that can see them. `evals/test_guard_runtime.py`.

### Stack-neutral prompts — three layers (since 1 Nov 2026)

Every system prompt is **role → shared engineering principles → the project's stack**, so no role hardcodes a language or a test framework.

1. **Role** — role.md body + generated role card (above). Role strings may carry `{stack:<var>}` tokens (`label`, `suite_path`, …) filled from the active stack.
2. **Shared principles** — `skills/shared/engineering-principles.md`, declared per role in `shared_skills:` (Hephaestus, Athena, Artemis): delivery = test case → test script → result; atomic tests; mock what you do not own; delivered tests are the spec; green is not proof by itself; the repo's declared checks decide. Waived only when the card says so.
3. **Stack** — `agents/<agent>/skills/stacks/<stack>/`: `stack.yaml` (`label`, stack-only `tools`, `vars`, Artemis's `routing` note) plus slot files. A prompt section that is stack-bound is a slot (`{_SKILLS["stack-workflow.md"]}`); every stack fills the same slots. Neutral skills stay in `skills/` and are listed in role.md `skills:`.

- **Which stack:** `core/roles.stack_for(agent, key)` = `<AGENT>_STACK` env → the card's project repo `.olympus/project.json` `"stack": {"app": "...", "e2e": "..."}` (read through `git show origin/main:` of an existing dev clone — no fetch, no clone) → the role default. Hephaestus/Prometheus use `app` (default `python-fastapi`), Artemis `e2e` (default `robot-framework`; `playwright` available). A declared stack with no folder gives the neutral layers only, never another project's rules.
- **Prompts are built per run:** `build_system_prompt(stack)` in Hephaestus/Artemis/Prometheus; `SYSTEM_PROMPT` = the default stack. With `ROLE_CARD=0` the default-stack prompts are byte-identical to before the split (proven on 1 Nov for all five).
- **Tools and guards follow the stack:** a tool a stack's `stack.yaml` claims runs only under that stack (`effective_tools`); guardrails carry `stacks=` (Robot dry-run, CSV-fidelity on Robot; pytest collect, templates, infra for python-fastapi; `tool.playwright_list` = `npx playwright test --list` on every spec write, fail-open without node). Artemis's tests-must-pass gate now also clears on `run_project_checks` → `Repo gates: PASSED`. `browser_run_code_unsafe` is in `NEVER_GRANT` — refused for every agent whatever a file says.
- **Playwright:** the run of record is `npx playwright test` through the repo's `.olympus/gates.json` (`run_project_checks`); a browser-driving MCP tool, once granted, is for authoring/selectors only. MCP client wiring itself is not built yet.
- Evals: `evals/test_role_files.py` (stacks fill the same slots, nothing leaks between stacks, stack tools ⊆ role tools, every positional slot provided, NEVER_GRANT nowhere, stack_for resolution, refusal by stack), `evals/test_stacks.py` (Playwright guard with the CLI stubbed; Artemis under playwright: routing, blocked commit until gates pass, re-write invalidates).

### Stack toolchain — the LOOP is neutral too (`core/toolchain.py`, since 2 Nov 2026)

The prompts went neutral on 1 Nov; Hephaestus's loop still knew Python (a test run = a command containing
"pytest", source = `src/` or `app/`, failures read from `FAILED path::name`). Now a stack declares its
**toolchain** in `stack.yaml` (`toolchain:`) and the repo overrides any key in `.olympus/project.json`
`"toolchain": {...}` (repo wins, key by key; unknown key / wrong type / unknown `results` = ValueError, loud):
`language, runner, test, test_markers, results (pytest|vitest|jest|exit-code), test_files, source_roots,
source_exts, setup, local_dirs, blocking, fixtures_file, infra_files, fence, example_*, probe, hints`.

- The loop asks the toolchain: is this command a test run, did it fail, which tests failed and were they
  already on origin/main (the pin), is this path source/test/config (DoD, endpoint-first hint), which
  commands never return, which file holds the shared fixtures. Hints and the protocol examples name the
  stack's runner, fence and example file; the identity is `Senior {stack:language} Developer`.
- `git_setup_workspace` runs the toolchain's `setup` (node-ts: `npm install`), hides its `local_dirs` in
  `.git/info/exclude`, and skips the `.venv` for a stack that declares local_dirs without it.
- Write guards follow the registry's `stacks=` (`file_ops._guard_applies`) — before, the registry said
  python-fastapi while the code ran them everywhere. `tool.infra_files` is neutral; the stack adds its own
  manifests (`requirements.txt` / `package-lock.json`). `core/progress` reads vitest/jest test ids too.
- Stacks: Hephaestus `python-fastapi` (its toolchain reproduces the old hardcoded behaviour; the
  `ROLE_CARD=0` prompt is byte-identical) and `node-ts` (vitest, `src/`+`lib/`, `npm install`). A declared
  stack with no folder gets neutral defaults — the exit code is the only verdict.
- `replace_function`/`move_functions` are language-aware since 6 Nov 2026 (`core/code_spans.py`): Python
  via `ast` as before (byte-identical spans), TypeScript/TSX/JavaScript via tree-sitter
  (`tree-sitter-language-pack`, already there for the KB ingester). A TS span includes `export`, the
  decorator and the JSDoc above; a replacement that drops `export` is refused; interfaces/types/enums/
  consts move through the same conservation door; the parser follows the file SUFFIX (a .py in a node repo
  is Python). New guard `tool.ts_syntax` (node-ts, react-native): a .ts/.tsx/.js that tree-sitter cannot
  parse is refused at write time with the line — before, a .ts write had NO syntax check at all. Parse
  only: the additive rule (what a rewrite may DROP) is still Python's. `evals/test_code_spans.py`.
  `skills/20-core-philosophy.md` was made neutral on 2 Nov (its FastAPI examples now live only in the
  python-fastapi slots) — the one deliberate change to the python-fastapi prompt's bytes.
- Proven live 2 Nov on `sakon779-lab/olympus-node-demo` (Jira ONODE): ONODE-1 switched to node-ts after
  setup, ran `npm install`, counted vitest failures, passed the repo's gates and merged as PR #1.
- `evals/test_toolchain.py` drives the real loop on node-ts against a real git repo with a scripted model.

### Skill Files (ALL agents)

- **Every agent's business rules live in `agents/<agent>/skills/*.md`** — edit rules there, not in `agent.py`. The code keeps only protocol sections (tool signatures, content delivery format, output format) because they are coupled to the parser and TOOLS registry.
- Two composition styles: Athena joins all skills in filename order at one insertion point; Apollo/Artemis/Hephaestus insert each file at its original prompt position via `_SKILLS["<filename>"]` (keyed dict) — the assembled prompt is byte-identical to the pre-refactor prompt.
- After changing any skill file or prompt logic, run: `python evals/test_prompt_assembly.py` (no LLM, checks all agents) — and for Athena also `python evals/run_athena_eval.py` (real LLM, stubbed Jira/git).

### Athena: Structured Rows

- Athena's LLM outputs test cases as a **JSON array** in a ```json block (never raw CSV) — `save_test_design` validates the rows (`_validate_rows`) and serializes with `csv.writer`, so CSV escaping is never the LLM's job. Raw CSV text is still accepted as a legacy fallback.

### Model Configuration — per-agent, `.env`-driven (no code change)

Each agent resolves its **full LLM config independently** via `settings.get_llm_config(agent_name)`:
`model · base_url · temperature · num_ctx · num_predict · timeout`. Resolution order is
**per-agent override → global default**. Agents call `query_qwen(history, agent="Athena", ...)`
(the `agent=` kwarg drives resolution); explicit kwargs (`temperature=`, `timeout=`, …) still win.

Global defaults + per-agent overrides use the pattern `<AGENT>_<PARAM>` (agent name UPPERCASE):

```env
# --- globals (fallback for every agent) ---
MODEL_NAME=deepseek-v4-flash             # default model (was qwen3-coder:30b on Ollama)
OLLAMA_BASE_URL=https://...runpod.net    # LEGACY: the pod is gone, this 404s. Agents use
                                         # <AGENT>_BASE_URL=https://api.deepseek.com/v1 instead
TEMPERATURE=0.2                          # NUM_CTX / NUM_PREDICT / LLM_TIMEOUT also global
OLLAMA_LOCAL_URL=http://localhost:11434  # local embeddings only (separate)
EMBEDDING_MODEL=bge-m3                   # must match the graph's 1024-dim vectors
EMBEDDING_NUM_GPU=99                     # GPU for embeddings: 2.355s -> 0.109s, ~0.85GB VRAM.
                                         # Set 0 if a VLM needs the card to itself
HF_HUB_OFFLINE=1                         # the reranker's 2.2GB model is cached locally;
                                         # without this the hub is asked on every load and
                                         # retries on a stumble — apollo startup 28-56s -> 10s

# --- per-agent overrides (any subset; empty/absent = use global) ---
ATHENA_MODEL=qwen2.5:14b
ARTEMIS_MODEL=qwen2.5-coder:14b
HEPHAESTUS_BASE_URL=https://bigpod-...runpod.net   # heavy agent on its own pod
HEPHAESTUS_TIMEOUT=300                              # long codegen turns
ATHENA_NUM_CTX=16000
HERMES_NUM_PREDICT=2000
```

Params overridable per agent: `MODEL`, `BASE_URL`, `TEMPERATURE`, `NUM_CTX`, `NUM_PREDICT`, `TIMEOUT`.
`get_model_for(agent)` still exists (model only); `get_llm_config(agent)` returns the whole set.
Note: Athena/Prometheus pin `temperature=0.0` in code (structured-output correctness) — that
explicit value wins over any `*_TEMPERATURE` env for those two.

### Design Contracts live in the project repo (since 1 Nov 2026)

`.olympus/contracts/<KEY>.json` (+ `<KEY>.md` for people) **inside the repo the card belongs to**, next to
`gates.json` / `project.json`. Not Olympus's job to hold them, and the spec diff lands in the same PR as
the code. `core/contract_store.py` is the only place that knows the path — never build it yourself.

- **Prometheus** writes into its own clone, checked out on the branch Hephaestus will resume
  (`feature/<KEY>-hephaestus-*`, newest still ahead of main, else `…-hephaestus-design` from main).
  `save_design_contract` = file only; `publish_design_contract` = **commit + push first**, then KB row
  `<KEY>-DESIGN` + Jira subtask. A revision after Hephaestus pushed is rebased onto his code, never forced.
- **Hephaestus** resumes that branch, so the file is in his workspace (`contract_path(key)`).
- **Themis / Apollo / `run_kb_sync` / Athena / Artemis** have no dev clone (or live in the QA repo): they read
  through `contract_from_git(key)` (newest copy: the card's branch, else main) and `delivered_contracts(scope)`
  (everything on origin/main = what already ships) — `git fetch` + `git show` on Prometheus's clone, no
  working tree touched. Athena/Artemis/Hermes gates read the KB copy, which `contract_copies` keeps honest
  against git (git wins). Read paths never clone: a missing clone returns None/[] with a warning.
- The 50 pre-move contracts were copied into each repo on branch `olympus/contracts-in-repo`
  (PLRS #89, payment #66, SOB2 #6). Until a PR is merged, that project's "delivered" set is empty.
  `D:\WorkSpace\design_contracts` is an archive with a MOVED.md; nothing reads it.

### Test layers, TDD and AI merge (since 2 Nov 2026)

- **Test obligations** (`core/test_obligations.py`): every contract item gets an id from the contract
  itself — `W<n>` worked_examples, `E<n>` error_contract, `X<n>` edge_cases, `B<n>` business_rules —
  and a layer: W/X = **unit** (developer, exhaustive), E = **both** (unit exhaustively + acceptance
  ONCE per distinct error over the real interface: the deployed stack has parsing / framework
  validation / serialization a unit test can bypass), B = **acceptance** (at least one QA case per
  rule). A contract moves one id with `"test_layers": {"W4": "both"}`. Ids are cited in test NAMES in
  brackets (`[W4] …`, `[E2][X6] …`).
- **Hephaestus** gets its unit ids in the first user message; `completion.unit_obligations` = the DoD
  refuses while one is uncited by a test on the branch. `completion.tdd_red_first` (guard hook) =
  a write to a source CODE file is refused until a test run FAILED in this round (after a test write,
  or on a resumed branch carrying test changes; module-not-found counts as red). Both read the repo's
  `.olympus/project.json` `"testing": {"tdd": …, "obligations": …}` = `enforce` (default) |
  `advisory` | `off`; env `OLYMPUS_TDD` / `OLYMPUS_OBLIGATIONS` overrides on this machine.
- **Athena (since 3 Nov 2026):** the CSV has a 9th column `Covers` (the ids a row proves) and
  `artifact.acceptance_covers` (`_validate_covers` → `core/test_obligations.acceptance_review`)
  refuses at save: a row with no Covers, an unknown id, a row citing only unit ids (W/X — a W may
  ride along on an E/B row), more than 2 rows on one E (`MAX_ROWS_PER_ERROR`), and an E or B no
  row covers (env-gated E exempt). A contract with no business rules may cite W alone on up to 2
  happy-path rows. Athena gets `brief(contract, "acceptance")` in her first message. Covers is
  optional in the row shape (no contract = nothing to judge), legacy 8-column CSVs stay valid,
  and amend-scope ignores it. Policy key `testing.covers` / `OLYMPUS_COVERS`.
  `evals/test_athena_covers.py`. Themis gate 2 re-runs `_validate_covers` on the CSV it reviews
  (`agents/themis/agent.py`, gate 2) — a CSV that passed Athena's save-time check is checked again.
- **Gate 2's advisor is heard, and every note is scored (18 Nov 2026, `review.rows_agree_with_contract`,
  `core/advisor_notes.py`).** Gate 2's LLM half reads each row against the obligation its `Covers` cites (the
  obligations by layer, unit ids named as never a gap, rows a later card amended left out). Its notes were only
  logged — ONODE-66's TC-006 note then cost a QA round to find again. Now a note that names a row of the APPROVED
  CSV goes to Athena once per card (`MAX_ADVISOR_ROUNDS`; `design.approved` with `advisor: True`): she fixes the
  row, or finishes `ADVISOR NOTES CHECKED:` with no PR quoting, for every questioned row, the contract's words that
  make it right (`checked_exit`). Gate 2 judges the file again either way, and an advisor round that does not
  finish never holds the card. The user's rule: a note must be right, and a wrong one is fixed where it is — so
  every note is recorded with its row's fingerprint (`logs/lessons/advisor_notes.jsonl`) and settled as
  changed / kept / gone; `python -m core.advisor_notes [PROJECT]` counts them and lists every KEPT note to read.
  Policy advisory = notes stay in the log. `evals/test_advisor_notes.py`.
  **"Checked" means the rows stand; a direct write may be ACCEPTED (29 Dec 2026, OLY-55).** ONODE-106's rule is a
  trigger writing `pass_registry`; the only form a direct `Execute SQL` row had was `SQL rejected by constraint`, so
  TC-015/017 expected accepted DELETE/INSERTs to be refused, and Athena's "ADVISOR NOTES CHECKED: the note was right …
  BLOCKED on saving" was read as "every row kept" — both rows reached QA main. Now `SQL accepted` is the fourth form
  (Steps = the write, Post-Assertions must read back its effect; Artemis's spec must `db.exec` it, never `.rejects`),
  and `checked_exit` refuses an answer that admits a note is right, a row corrected or a save blocked.
  `evals/test_db_rule_rows.py`, `evals/test_advisor_notes.py`.
  **A card's test design reaches QA main with its code (29 Dec 2026, OLY-56).** The CSV PR used to merge at gate 2
  while the app PR was open; ONODE-106's own rows became "delivered" at once and each fix needed `modifies.cases`
  (two extra design rounds). Now `testcsv.approved` holds the PR; `on_code_merged` (before Hermes) and
  `on_deploy_done` merge every open `feature/<KEY>-Athena-*` PR of the card (`_merge_card_csv_prs`, found by the
  card, not Athena's current branch). `CSV_MERGE_AT=approved` restores the old timing. `evals/test_csv_publish.py`.
  **A QA-isolation claim is checked when the contract is saved (29 Dec 2026, OLY-57, `core/qa_isolation.py`).**
  ONODE-106's revision named "a high RATE_LIMIT value" (the compose sets `PASSES_GET_RATE_LIMIT_MAX`); only Hermes's
  `deploy.qa_isolation` compared it with the compose — after the merge, so Liquibase ran and the deploy halted.
  `contract.qa_isolation_set` (Prometheus's save) runs the same logic against the project's `deploy.compose` on
  origin/main (dev clone, `git show`; unreadable = not refused) and lists what the compose sets. Over the 50
  delivered ONODE contracts it names ONODE-106 and ONODE-15 (a variable named in an explanation — Hermes would
  halt that one too). `evals/test_qa_isolation_at_save.py`.
  Same day: Prometheus's live dry-run (`schema_gate.dryrun_sql`) no longer replays the card's `schema_changes` on a
  database whose `databasechangelog` already ran them — a one-sentence revision after the deploy was refused four
  times as "constraint … already exists". `evals/test_dryrun_after_deploy.py`.
  **The developer is not started again on a contract he already delivered (29 Dec 2026, OLY-58).** Every Athena-only
  revision ends in `testcsv.approved`, which started Hephaestus each time (ONODE-106: one run for nothing, one 52-step
  "no code written" on a merged branch). The chain records the contract fingerprint of his last FINISHED round
  (`logs/chain/dev_rounds.json`); same contract + no app defect waiting = no round (code merged → `code.merged`, else
  the PR waits). A revised contract, a defect, an unreadable contract or `HEPHAESTUS_SKIP_SAME_CONTRACT=0` runs him.
  `evals/test_dev_round_skip.py`.
  **A chain the provider's money stopped resumes on its own (30 Dec 2026, OLY-59, `core/chain_pause.py`).** ONODE-107
  (a vuln fix card the daemon started) met DeepSeek's 402 "Insufficient Balance" at Prometheus's first call on 29 Dec;
  the retry wrapper asked three times, the chain resumed once into the same 402 and stopped, and the card sat in To Do
  after the top-up until a person asked. Now `query_qwen_with_retry` stops at a spent quota (`quota_spent` ≥
  `LONG_SPENT_S` 600 s), `llm_client.spent_since(agent, t)` tells the chain, and `_run_resuming` RECORDS the round
  (card, agent, job id, the event it handled with its payload → `logs/chain/paused.json`) instead of resuming it, with
  one card comment. Every KB sync round (`paused` step, `python -m core.chain_pause --resume`) starts `run_fullchain.py
  <KEY> --resume-paused` once DeepSeek's free `/user/balance` says `is_available` (another provider: the wait it named
  has passed), never while a chain runs, never for a Done card; the halted agent continues its own job from its
  checkpoint (`chain_pause.take`). `python -m core.chain_pause` lists what is paused. `evals/test_chain_pause.py`.
  **Three small gate fixes (30 Dec 2026, OLY-60).** (1) Two checks that refuse each other's fix stop the round:
  ONODE-102's saves alternated between the additive schema gate (refusing its FOREIGN KEY) and the declared-keys gate
  (refusing the contract without it) seven times, and the identical-rejection counter never passed 1.
  `prometheus._flip_flop` counts the alternating suffix of the round's rejection signatures (`rejection_sigs`, kept
  in the checkpoint): at 4 the designer is told to stop with "BLOCKED: two checks refuse each other" quoting both, at
  `MAX_IDENTICAL_REJECTIONS` (6) the round stops. (2) A Themis LLM reviewer reads the whole contract
  (`themis._contract_text`, `THEMIS_CONTRACT_CAP` 40000): gate 1 cut it at 6,000 and gate 3 — the reviewer that
  DECIDES — at 4,000 characters while all 51 delivered ONODE contracts are longer (median 12,462); gate 1's advisor
  kept calling the contract "truncated". (3) `qa_isolation`'s bare-name claim counts a variable only in a sentence
  that SETS something, after the verb (`_set_mentions`): ONODE-15's "mock gateway slower than
  PAYMENT_GATEWAY_TIMEOUT_MS" explains a test, and a revision of ONODE-15 would have been refused (Hermes would halt).
  `evals/test_rejection_flip_flop.py`, `evals/test_qa_isolation_at_save.py` §1b.
  **A guard that cannot decide refuses (30 Dec 2026, OLY-61; after arXiv 2612.22175 — 16% of 2,639 public agent
  hooks fail open, 94/100 Bash hooks pass malformed input).** Olympus's own fail-open points, found by reading the
  guard paths: a role.md that did not parse made every hook of that agent vanish (`guard_runtime.active_hooks`) AND
  granted every registered tool (`roles.refuse_undeclared_tool`); a hook that raised took the round down or lost a
  tool's result after it ran; the pre-write checks treated a TIMEOUT (`pytest --collect-only`, `robot --dryrun`,
  `npx playwright test --list`) as "guard unavailable" and let the write through. Now: role.md present but
  unreadable → every tool refused (a MISSING file is still "not an Olympus agent" — evals drive fake agents); a
  declared hook that cannot be imported, a before-hook that raises or answers a non-verdict → Block, the tool does
  not run; an after-hook that raises → the result is kept with a note that it is unchecked, except a platform
  invariant's (`tool.untrusted_fenced`), whose output is WITHHELD; policy unreadable → enforce; a check that times
  out refuses (`file_ops._guard_timeout_refusal`). Deliberate fail-open kept, by name: no binary to run the check
  (no pytest / robot / node) is no verdict about the file. Every fault is a `guard_fires` row with outcome `error`.
  `evals/test_guards_fail_closed.py` injects the faults (all 21 real hooks × malformed calls, broken role, unloadable
  hook, non-verdict, broken policy, raising after-hooks, raising/refusing/timing-out pre-write checks with a canary
  file) and counts FAIL-OPEN and CANARY — both 0.
  **Every answer outsiders can write is fenced, by who writes it (30 Dec 2026, OLY-62; the brief's reading of arXiv
  2612.43005).** The fence covered the card, the KB and the mockups; a repo file anyone with a PR writes, a program's
  output (a test run prints the app's answers and data), the app Ares attacks and the KB Apollo itself reads reached
  the model bare. The taint is one registry, `core/untrusted.SOURCES` (tool → card | kb | repo | run | target |
  records), each kind with its own header saying who wrote it (`WHO`); the hook reads it, Apollo declares the
  guardrail now, a failed RUN is fenced too (a red test prints the app's output), and the fence runs after every
  other after-hook (a hook reading "Repo gates: PASSED" at the start sees the output, not the marker). A fenced file
  copied into an edit still matches: `run_tool` restores broken action keys in a tool's ARGUMENTS
  (`untrusted.unneutralize` — the loop parses actions from the reply, never from an argument).
  `evals/test_fence_sources.py`: every granted tool is a source or named as Olympus-written with its reason (a new
  tool fails until classified); 50 planted answers through 8 agents' source tools — UNFENCED 40 before, 0 after;
  EXECUTED (a lazy reply echoing the answer has the planted action parsed) 0.
- **Playwright suites do the row's whole world (since 3 Nov 2026).** The QA repo's
  `resources/playwright/fixtures.ts` is the TS twin of `keywords.robot`: `api` (sends this test's
  `X-Request-Id`), `db` (`exec`/`rows`/`value`), `mock` (`arm`/`received`/`clear`, scoped to the
  request id, cleared after each test — never `/mockserver/reset`), `dynamicId`; addresses come from
  the project's `playwright.config.ts` `use: { dbUrl, mockUrl }`, and suites run `fullyParallel`.
  `tool.spec_fidelity` (`_check_spec_fidelity`, Artemis, playwright only) = the Robot CSV-fidelity
  checks plus the row's world: `Execute SQL` → the test uses `db`, Post-Assertions → `db.value`/
  `db.rows`, `Mock …` → `mock.arm(`. A Note on write, publishing blocked until it agrees.
  ONODE's QA stack has Postgres :5442 + MockServer :1087 (`SCHEMA_DB_ONODE`). `page.route` is not a
  stub for an API test: it only intercepts the browser, never the app server's own calls.
  `evals/test_spec_fidelity.py`.
- **Every project reaches the KB (since 3 Nov 2026).** Code autosync on `code.merged` resolves the
  repo from `DEV_REPO_URL_<PREFIX>` and reads Apollo's OWN clone (`<Repo>_Apollo`, binds CodeNodes to
  the merged card); PLRS/SCRUM keep their old clone because CodeNode ids are absolute paths. A green
  `run_project_checks` syncs the specs the branch changed into TestScript nodes
  (`tools/sync_test_pipeline.sync_spec_pipeline`). `run_kb_sync.py` runs its children with UTF-8 I/O
  — it had been dead since 26 Aug on a cp874 console. Playwright verdicts reach the graph too:
  the project's playwright.config writes a JSON report (`results/playwright/<service>.json`) and
  Artemis's `run_project_checks` ingests the one THIS run wrote — red runs included — through
  `tools/sync_test_results.sync_playwright_results`, the same writer as Robot's output.xml
  (TestRun, EXECUTED, `last_status`, infra-failure rule). `evals/test_kb_sync_coverage.py`.
  The daemon also (a) ingests every registered project's recent main into Apollo's clone
  (`tools/sync_registered_code` — merges made outside the chain, e.g. SOB2's own session, have no
  code.merged event) and (b) checks `tools/check_kb_coverage`: every suite on QA origin/main has
  TestCase + TestScript + last_status, every registered project with a published design has
  CodeNodes. A gap makes the round's drift unclean on /monitor.
- **Regression of record = CI, jobs as code (since 3 Nov 2026).** QA repo `jenkins/jobs.groovy`
  (Job DSL) defines the jobs; seed job `Olympus-Seed-Jobs` polls main and applies it, so a job is
  added by a PR — no Jenkins admin or token for anyone. `jenkins/playwright.Jenkinsfile` (param
  SERVICE) = npm ci → playwright → JUnit page + archived reports + `sync_test_results` (run id
  `jenkins-<service>-<n>`). `Olympus-ONODE-Regression` #1: 85/85, 82 linked. PLRS's Robot job is
  moving into jobs.groovy (qa#213); PLRS left it on 15 Nov 2026 (qa#314, project ended). `python -m tools.trigger_jenkins --job ONODE`.
  **Not every team uses Jenkins:** `core/ci.py` reads `.olympus/project.json` `"ci": {"kind":
  "jenkins"|"github-actions"|"none", "regression": <job | workflow file>}` and
  `python -m tools.run_regression <KEY>` starts it — jenkins queues the job; github-actions runs
  `gh workflow run` (self-hosted runner: a cloud runner cannot reach this machine's QA stack) and
  `--collect` pulls the run's artifacts; none (= nothing declared) runs the QA repo's gates in
  Olympus's own clone (`<qa>_Regression`, never an agent's) with no LLM. Every report goes through
  `sync_test_results.sync_any_results`: Robot output.xml, Playwright JSON, or **JUnit XML** — the
  report every stack and CI writes, so a new stack or CI needs no new parser. `evals/test_ci_regression.py`.
- **Ares, the red team (since 4 Nov 2026).** `python run_ares.py <KEY>` attacks the card's QA
  deployment (target = `.olympus/project.json` `security.targets`, else `deploy.url`; local hosts
  only unless `ARES_ALLOW_HOSTS`). Every request goes through `core/security_probe.py`: paths only
  (an absolute URL is refused), `ARES_MAX_PROBES` (150) per run and `ARES_MAX_BURST` (20), a
  read-only single-SELECT `query_db`, MockServer stubs scoped to its own X-Request-Id. A finding
  is stored (`logs/security/findings.jsonl` + `(SecurityFinding)-[:FOUND_IN]->(Ticket)`) only if
  its steps replay from scratch and show the hole; `python -m tools.replay_finding <id|KEY|--open>`
  replays with no LLM (Aegis's verification, a nightly security regression). `evals/test_ares.py`.
- **A round that did not attack is never "0 findings" (16 Nov 2026, `security.round_attacked`).** ONODE-58's chain
  logged "Ares exited 0, 0 new finding(s)" after a round that stalled on its second probe; read back, 8 of 28 rounds
  had ended stalled (four after 0–3 probes: ONODE-32, 38, 46, 58) and every one read as clean. Every round now
  leaves a row in `logs/security/rounds.jsonl` (outcome, probes, steps, findings); `security_probe.round_gap` says
  why a round is not an attack (stalled / halted / refused / under `ARES_MIN_PROBES` 5 with no finding); the chain
  runs such a round once more (`ARES_RETRIES`), then comments on the card that the red team did NOT attack; the
  nightly says `NOT SWEPT` and exits 1; `run_ares.py` exits 3. Three causes sat under the stalls. (1) The parser's
  quote repair ran over valid JSON whenever prose stood around the action and rewrote the quotes of SQL strings —
  ONODE-29's whitespace-padded-txn_id finding was confirmed three times, refused four and lost (8 Nov); over 9,710
  recorded replies it had destroyed 81 readable actions (Artemis 63) and changed 3. It now runs only between
  objects that already decode (`parser._fix_quotes_outside_json`). (2) A long value could only be typed and was
  cut at the output limit (25 replies): `{{repeat:A:5000}}` in a path / body / header / stub is built at send
  time, in a probe and in a replay (`expand_payload`, `ARES_MAX_PAYLOAD`). (3) Markup with no tool name (40
  replies) cannot be translated and the loop only said "no action JSON found": `parser.why_no_action` says what
  was unreadable (Ares, Aegis, Iris), and `ARES_TOOL_MODE=native` is wired — the provider's structured call, no
  markup. Live the same day on ONODE-58 in native mode: 56 steps, 54 tool calls, 73 probes, finished; one reply
  typed 24,267 zeros, was told so, and the next reply sent `/passes/{{repeat:0:5000}}1`; tokens per call as in text
  mode (24k in, 97% cached) — so **`ARES_TOOL_MODE=native` is set in this machine's `.env`**. ONODE-29's lost
  `record_finding`, read from the history by today's parser and sent through Ares's own gate, replayed OPEN eight
  days later: SEC-ONODE-29-3. `evals/test_ares_round.py`, `evals/test_parser_dsml.py` §9–11,
  `evals/incidents/2026-11-16-ares-round-not-attacked.md`.
- **Aegis, the blue team (since 4 Nov 2026).** `python run_aegis.py <SEC-id|KEY>` replays the finding,
  reads the contract and the code (Apollo's clone, `read_source`), triages, designs the defense in
  layers (prevent at the boundary · contain: circuit breaker / rate limit / kill switch · detect &
  recover: audit, reconciliation, runbook) and opens ONE fix card (`create_issue_like`: same issue
  type as the attacked card, linked, labels security + the id; the red team's steps and the replay
  as done-when) — the normal chain builds it; Aegis writes no code. `close_finding` closes only on
  a CLOSED replay (`security.close_requires_replay`). Findings live in the log, the KB and
  Postgres `security_findings` — the Grafana token dashboard's Security row and the /monitor
  red/blue box (`/security/stats`) read it. `evals/test_aegis.py`.
- **Designed behaviour is not a finding (8 Nov 2026, `security.documented_behaviour`).** SEC-ONODE-16-2 called
  POST /passes's 409 and 'MISMATCH' outcome "undocumented" — ONODE-29/31 had designed both (the attack surface
  is cut at 12000 chars). `security_probe.documented_behaviour` cites every delivered contract that designs what
  the evidence shows; `record_finding` refuses an "undocumented" claim over it and asks `documented_by` when
  the design itself is the hole (an oracle); Aegis may dismiss such a claim naming the design. Also: a step's
  `stub` is an `arm` (`normalize_steps`) and a replay clears stubs first — the finding had passed on its
  probes' leftovers. `evals/incidents/2026-11-08-sec-onode-16-2.md`.
- **A finding is a record a machine checks; the blue team's triage is a second check (12 Dec 2026, OLY-47,
  `core/finding_record.py`; ideas from cloudflare/security-audit-skill, MIT — the user chose two of six).** Of 16
  findings 5 were false positives (SEC-ONODE-15-1, 16-2, 32-1, 42-1, 50-1) and every one gave an outside attacker
  nothing new; each had been caught afterwards by a guardrail written for its one shape. (1) `record_finding`
  now names `attacker`, `missing_control`, `root_cause` (`file:line — what it does wrong`, checked against the
  project's origin/main; no clone = recorded as not verified, never refused), `gain` (what it adds to what that
  party could already do — `nothing` is refused) and `blast_radius` (other-users | other-tenants | operator) and
  one of 11 attack classes (`fr.CATEGORIES`, the log's old free-text names alias in) — refused before a replay is
  spent (`security.finding_names_boundary`; in native mode the schema requires them, `fn.schema_required`). Ares
  got `read_source`. Each finding carries a FINGERPRINT the code derives, `PROJECT|class|METHOD /template|file`
  (`security.finding_fingerprint`): the same root cause open is not recorded twice, dismissed is refused unless
  `new_evidence` says what the dismissal missed (`reconsiders`), closed is recorded with `regression_of`; the
  attack surface opens with the project's decided root causes and their reasons. Records are v2, validated
  against `core/schemas/security_finding.schema.json` before they are stored; older records keep working.
  (2) `triage_finding(finding_id, verdict, severity, input_controller, before, gain, blast_radius, preconditions,
  reason, evidence, …)` — five facts written BEFORE the verdict, and `fr.triage_problems` refuses a verdict that
  does not follow (gain `nothing` cannot be confirmed; confirmed reaches someone other than the attacker; critical needs no precondition;
  `primitive` names what it would need and give; `evidence` is a checked `file:LINE` or a contract obligation
  `<CARD> <ID>`) (`security.triage_facts`). Aegis's prompt carries the shared severity anchors
  (`fr.SEVERITY_SCALE`). Only `confirmed` opens a fix card; `primitive`/`unclear` wait for a person; `refuted`/
  `not-security` → `dismiss_finding` when the existing rules allow it, else status `refuted`, held for a person
  (an outsider can replay it, so no agent dismisses it) — `auto_fix_decision` starts nothing, and the chain
  comments the facts on the attacked card. The person: `python -m tools.finding_decide <SEC-id> [--dismiss
  "<reason>" | --uphold "<reason>"]`. Postgres `security_findings` gained `fingerprint`, `triage_verdict`,
  `blast_radius`. Not taken (yet): a threat model file, a coverage ledger, variant search.
  `evals/test_finding_record.py`.
- **A variable the service fails closed without runs SET on QA (9 Nov 2026, `contract.qa_env_declared`).** ONODE-42's
  contract put the not-configured 503 (RECONCILIATION_TOKEN unset) at acceptance and the token check at unit; Athena was
  refused 8 times by a Covers hint that named a fixed example. Now `test_obligations.required_env` finds the variable an
  error says the service fails without, `not_on_qa` moves its not-set behaviour to unit, the contract must carry
  `"qa_env": {NAME: value}` (what QA runs with and its tests send), Hermes's `deploy.qa_isolation` halts when the compose
  does not set it to that value, and Athena's unit-only refusal names the contract's real acceptance ids plus the
  `BLOCKED: contract gap` way out. `evals/incidents/2026-11-09-onode42.md`, `evals/test_acceptance_on_qa.py` §3c.
  Same card: `contract.delivered_rows_affected` — a request header the contract newly requires (an error says it is
  absent) names, at Prometheus's save, every delivered QA row on main that calls the endpoint without it and asks for
  them in `modifies.cards`; ONODE-42's 8 rows across 3 cards would otherwise have read as ENVIRONMENT RED at the run
  (`amend_scope.required_headers` / `rows_missing_header`, `evals/test_cross_card_amend.py` §4d).
- **A correct row the app fails goes to the developer (9 Nov 2026, ONODE-53).** Artemis's `report_app_defect` (only after a run, a real row of the CURRENT card) ends the round with `APP DEFECT:` lines; `on_deploy_done` sends them as `code.rejected` once per card per process (with disputes, Athena goes first and the defects ride the developer round her approval starts). Before, his only verb was `dispute_test_row` and a right row went to Athena. Same card: rows a run disputed are the round's own work at Athena's amend-scope check (`amend_scope.disputed_cases`), and `artifact.ui_state_rows` also refuses `HTML contains` of a text only an acted state shows. `evals/incidents/2026-11-09-onode53.md`.
- **A row another card's contract declares is amended before anything follows it, and a developer who is right can
  say so (16 Nov 2026, ONODE-60).** ONODE-60 trims the gateway txn_id; ONODE-12's delivered TC-004 said "stored as
  received". Prometheus declared the row in `modifies.cards` and then four places let it through: Athena's
  delivered-file paragraph (added that morning) read as forbidding the amendment; gate 2 logged the unchanged
  declared row as "not a gap"; Artemis reported the red as an APP DEFECT of "ONODE-60 TC-004" (the card has a
  TC-004 of its own) and, in the recovery round, rewrote ONODE-12's test ahead of its row — green suite, merged
  PR, a spec and a CSV on main saying opposite things; and Hephaestus, handed a "defect" that was the contract's
  own B2, changed nothing and was refused by the Definition of Done three times. Now: the paragraph speaks of THIS
  file and lists `modifies.cards` rows as the round's work; `amend_scope.csv_amended_on_main` (a commit of the
  changing card has touched that card's CSV on origin/main) makes a declared-unchanged row a gap at gate 2
  (`review.amend_scope`) and refuses a declared test changed ahead of its row (`tool.spec_amend_scope`);
  `report_app_defect` takes only a row of THIS card the last run shows red (the hook keeps the red by card);
  and Hephaestus has `contest_defect(case_id, rule_id, reason)` (`tool.contest_cites_contract`: a handed defect,
  a real obligation of the contract) — the round ends `DEFECTS CONTESTED — no code change`, the chain
  (`_contested_events`) sends each row to Athena as a `CSV DISPUTE`, marks the round CSV-only so the developer is
  skipped, and stops for a person on a second contest of the card (`MAX_DEFECT_CONTESTS`). The same day's two
  wrong gates at Athena's save (a constraint a DELIVERED card declared; a two-step expectation read as its first
  status) and Hermes's smoke posting an example's wire description (`raw_body` + `content_type`, ONODE-61) are
  in `evals/incidents/2026-11-16-onode60-two-gates.md`, `…-onode60-declared-row-unamended.md`,
  `…-onode61-smoke-wire-form.md`. `evals/test_defect_contest.py`, `evals/test_cross_card_amend.py` §7–8.
- **A rule another card owns is computed by ITS oracle (9 Nov 2026, `contract.delivered_oracles_agree`).** ONODE-23
  re-stated pass pricing as car 500/month in both examples and rules_code; the self-check passed because both copies
  were wrong. `core/oracle_agreement.disagreements` runs every delivered same-endpoint oracle on the contract's
  worked-example inputs; a value two or more of them agree on that this contract contradicts is refused at save
  (inputs the delivered oracle never reads, and cards declared in `modifies.cards`, are skipped).
  `evals/incidents/2026-11-09-onode23-pricing.md`, `evals/test_cross_card_amend.py` §4e.
- **A fix card fixes what the replay shows, and is Done when the replay is closed (17 Nov 2026, ONODE-68).** The fix
  card of SEC-ONODE-66-1 (a malformed Content-Length header rejected before routing) was titled "unmatched routes";
  the designer parked `content-length` in `notes` as narration and designed for unmatched routes. The chain went green
  end to end in nine minutes — 385/385, card Done — with the replay as OPEN as before. Now
  `contract.fix_covers_replay` (`security_probe.fix_coverage_problems`) refuses a fix card's contract while a header or
  query parameter an EVIDENCE request sends is named by no obligation (notes do not count); the fix card's design
  task carries the replay's requests and the red team's account; QA green does not move a fix card with an open
  finding (`on_tests_passed_done`) — the CLOSED replay does (`on_tests_passed_close_findings`); and an OPEN replay
  after the fix shipped is ONE `design.requested` for the fix card (`MAX_FIX_REPLAY_REVISIONS`), then a person's.
  Same card, the night before: an escaped quote in a card is a quote (`\"error\"` had been read as the literal
  `error\` — 21 identical refusals), and every save rejection goes through one counter that stops the round at the
  sixth. `evals/test_security_choreo.py` §3c, `evals/incidents/2026-11-17-onode68-green-and-still-open.md`.
- **Red/blue in the choreography (since 4 Nov 2026).** `tests.passed` → `on_tests_passed_ares` →
  one `security.finding` per NEW finding → `on_security_finding` (Aegis) → fix card →
  `design.requested` for it only when `security.auto_fix` admits it (9 Nov 2026: `true` | `false` | a severity =
  that severity and above; `security_probe.auto_fix_decision` still keeps for a person a finding no attacker reaches
  alone or one that says the design is the hole; the fix card gets a comment saying which and why). When the FIX card
  passes QA, `on_tests_passed_close_findings` (7 Nov 2026) replays its finding with no LLM and closes it
  only on CLOSED through Aegis's `close_finding`; OPEN/INCONCLUSIVE is a comment on the card (a scene
  step that holds before and after the fix wants `"setup": true`, a person's call). Ares/Aegis run as their
  OWN process (`run_agent_process`): run id / issue key are process-wide globals and each agent
  tags a fresh run, which in the chain's process would re-tag every other agent's tokens. Each
  child gets its own `RUN_TOKEN_CAP` (`ARES_RUN_TOKEN_CAP` 1M, `AEGIS_RUN_TOKEN_CAP` 600k,
  `SECURITY_TIMEOUT_S` 3600), logs in `logs/security/`. Policy = `.olympus/project.json`
  `"security": {"red_team": "per-card"|"nightly"|"off", "auto_fix": false, "nightly_sweep": true}`
  (`security_probe.red_team_policy`; undeclared = per-card when a target resolves, else off;
  `ARES_PER_CARD=0` = nightly only on this machine; `nightly_sweep: false` (6 Nov 2026) leaves the
  project out of the nightly Ares sweep — the night's one LLM spend, ~$0.05 for ONODE — while
  per-card attacks and the free replay of its closed findings go on; the user chose it for ONODE). **Nightly** (`tools/security_nightly`, started
  once a day by `run_kb_sync` at `SECURITY_NIGHTLY_HOUR`, default 2): every CLOSED finding replayed
  — OPEN again → reopened with a dated note — then one Ares sweep per opted-in project from its
  newest delivered card (`ARES_NIGHTLY_TOKEN_CAP`, `ARES_NIGHTLY=0` skips) and Aegis on each new
  finding. `evals/test_security_choreo.py`.
- **Several apps in one repo (monorepo, since 4 Nov 2026).** `.olympus/project.json` may declare
  `"apps": {"api": {"root": ".", "stack": {...}}, "mobile": {"root": "mobile/", "stack":
  {"app": "react-native", "e2e": "maestro"}, "qa": {...}, "toolchain": {...}}}` + `"default_app"`.
  An app entry is a PARTIAL manifest laid over the top level one level deep
  (`project_manifest.for_card`), so every reader — stack_for, toolchain, qa.service, deploy, ci,
  testing, security — answers as the CARD's app with no change of its own. The card's app = its
  contract's `app` (Prometheus is told the apps and `_check_app` requires one); no contract yet =
  `default_app`. Publishing a contract drops the cached git copy + declaration
  (`contract_store.forget`, `roles.forget_declared`) so later agents in the same chain see the new
  app. A single-app repo is untouched. `evals/test_monorepo.py` proves ONODE's real manifest
  rewritten as apps answers an API card identically.
- **Mobile stacks (since 4 Nov 2026).** Hephaestus `react-native` (Expo; jest + React Native
  Testing Library; every element QA touches carries a `testID`; no Metro/emulator/build — Hermes
  builds) and Artemis `maestro` (one flow `tests/<svc>/<KEY>/<CaseID>.yaml` per CSV row, elements
  by testID, run of record = the QA repo's gates → `maestro test` → JUnit). Athena's mobile row
  form is `Screen shows ['…']` — it covers a declared API error by showing its `detail` verbatim
  (the device never sees a status). `tool.flow_fidelity` (maestro only) = one flow per row,
  launchApp, every screen text asserted; warned on write, publishing refused until it agrees.
  **Hermes builds the app** when the card's app declares `deploy.android` (`core/mobile_deploy`):
  after the API deploy + smoke it runs `npm install` → `expo prebuild --platform android` →
  `gradlew assembleRelease` with `EXPO_PUBLIC_API_URL` baked in (release = JS bundled, no Metro)
  → boots the AVD headless if no emulator runs → `adb install -r` → package listed. A gate may
  carry `"when_changed": "<path>"` (`repo_gates`): it runs only when the branch touches that path,
  so an API card's QA round skips the Maestro gate; the regression of record runs all
  (`all_gates=True`). Maestro's JUnit (`results/maestro/*.xml`) reaches the KB like Playwright's.
  `evals/test_mobile_stacks.py`.
  **What a suite file is lives in ONE place, `core/suite_files.py` (11 Nov 2026):** `.robot`, `.spec/.test.*`
  and a Maestro flow `<KEY>/<CaseID>.yaml` — the retired-cases and KB-coverage drift checks, Artemis's
  post-green KB sync (`sync_flow_pipeline`) and the tests-must-pass re-arm all ask it. Each had its own
  pattern without flows: ONODE-14's 11 flows read as a deleted suite every round and never became
  TestScripts. `evals/test_suite_files.py`.
- **One deployment per kind of test (since 4 Nov 2026, `core/environments.py`).** Functional
  (many atomic tests in parallel), security (breaks things on purpose) and performance (measures
  time) never share a stack. `.olympus/project.json` `"environments": {"security": {...},
  "perf": {..., "exclusive": true}}` — each `{project, url, mock_url, db_url, env, health_path}`;
  `env` goes to `docker compose` as variables (the compose file reads its ports and settings from
  them). Hermes deploys the merged code to every declared environment after the functional
  deploy (schema_changes applied to each env's `db_url`; reported, never blocking). Ares targets
  `security` (`targets_for`), `run_k6` targets `perf`. An exclusive run holds a machine-wide lock
  (`environments.exclusive`); the functional gates (`run_repo_gates`) and the red team
  (`Session`) wait for it. No environments declared = everything on `deploy` as before.
  `evals/test_environments.py`. Related: a contract that keeps state across requests must
  declare `shared_state` (how the parallel QA suite stays independent of it — ONODE-15's breaker
  was opened by the suite's own tests), and a finding is checked for attacker reachability
  (`security.attacker_reachable`).
- **Performance budgets = k6, owned by Artemis (since 4 Nov 2026).** A contract MAY carry
  `"performance": [{"endpoint": "POST /passes", "vus": 10, "duration": "30s", "p95_ms": 300,
  "max_error_rate": 0.01}]` (only when the card asks for speed; `core/perf_budget.validate` at
  Prometheus's save — endpoint must be the card's, vus 1..200). Artemis gets `perf_budget.brief` in
  his FIRST message (system prompts unchanged), writes `tests/<service>/perf/<KEY>.k6.js` with the
  budgets as k6 thresholds verbatim, and `run_k6` runs it against `deploy.url` — refused before
  running if a budget is missing or loosened (`script_problems`); k6's own threshold verdict
  decides (exit 99 = crossed). `completion.perf_budget` blocks publishing until a run passed this
  round; rewriting the script re-arms it. k6 v2.3.0 at `D:\Tools\k6\k6.exe` (`K6_BIN`).
  **Every run is kept (19 Nov 2026, `core/perf_results.py`):** the summary used to live in a temp folder and
  reach nobody. Now each `run_k6` writes one record — per budget: endpoint, VUs, duration, budget, measured
  p95/avg/max, error rate, requests, held — to `logs/perf/runs.jsonl`, Postgres `perf_runs` and the KB
  `(:PerfRun)-[:MEASURED]->(:Ticket)`, with the deployed commit. `python -m core.perf_results [KEY|PROJECT]`
  prints the trend per endpoint. Until then no ONODE contract had ever declared `performance`, so k6 had never
  run on a card (the perf stack was deployed every card and measured nothing).
  **A card that only MEASURES has a path (20 Nov 2026, `perf_budget.is_measurement_card`):** budgets,
  `files_to_touch: []`, no `schema_changes`, no acceptance id, no `modifies.cards`. Before, no acceptance id
  meant "no QA work" — the deploy step ran the regression and k6 never ran — and the developer was asked to
  implement nothing. Now Athena and Hephaestus are skipped (the chain opens the contract PR itself, as for a
  test-maintenance card), Artemis gets the card (his missing CSV is expected), and k6 gets `__ENV.MOCK_URL`
  (the perf stack's MockServer) for a `setup()` seed that needs a dependency stubbed.
  **The perf regression = a Jenkins job (21 Nov 2026, `tools/run_perf.py`).** Artemis runs a card's script
  once; a later card that slowed an endpoint and declared no budget was never measured. QA repo
  `jenkins/jobs.groovy` → `Olympus-ONODE-Perf` (H 3, `jenkins/perf.Jenkinsfile`) runs on the HOST node
  (`olympus-host`: a load test through Docker's network measures the network; it must hold the same
  `environments.exclusive("perf")` lock run_k6 holds) and calls `python -m tools.run_perf <P> --qa-dir
  <checkout> --service <folder> --junit … --source jenkins-perf-<n>`: every `tests/<svc>/perf/<KEY>.k6.js` on
  main, held to ITS card's contract budgets (a loosened script is an error, never run), the same ledger tagged
  with `source`, JUnit one case per threshold (exit 0 held · 3 crossed = UNSTABLE · 2 could not measure).
  Grafana **Performance Budgets** (`grafana/dashboards/performance-budgets.json`) reads `perf_runs`: p95 as a
  share of its budget, p95, error rate, latest run per endpoint. Found while building it: **k6 passes a
  threshold over zero samples** — ONODE-76's second run sent 0 GETs (its setup seeded nothing: a txn_id fixed
  per VU is taken on a re-run, and there is no DELETE to clean up with) and "held" the GET budget; a budget
  with 0 requests is now not held everywhere (`perf_results.unmeasured`, run_k6, run_perf), and the brief says
  seeds are unique per RUN and an empty scenario must `fail()`. Also: the ledger path is anchored to the
  checkout (a run from a worktree wrote a second ledger), `ts` carries its UTC offset (a naive Bangkok time
  went into TIMESTAMPTZ 7 h in the future), and `test_environments` no longer writes a fake run into the real
  stores. `evals/test_run_perf.py`, `evals/test_perf_budget.py` §3c.
  **Throughput, capacity and load profiles (26 Nov 2026, `core/perf_profiles.py`, user's design).** A budget run is
  closed-loop (N VUs back to back): when the app slows, VUs send fewer requests and the p95 still holds —
  jenkins-perf-1 quoted at 6,432 req/s against 9,070 the day before, every budget "held". Now every budget row
  carries `rps`, and `run_perf --profile` drives the card's OWN scenario OPEN-loop (k6 `constant-arrival-rate`)
  through a generated wrapper that imports the script and takes the scenario NAMED by the budget's tag (its
  `exec`, `setup`, `teardown`; Artemis's brief says so): **stress** steps the rate ×2 then bisects until the budget
  breaks (p95/errors over, iterations dropped, < 95% of the rate sent) — the last rate that held is the CAPACITY,
  judged against a BASELINE a person approved (`python -m tools.perf_baseline <KEY> --approve <run|latest>`,
  `logs/perf/baselines.jsonl`; never an agent or a scheduled run — a baseline that follows a regression down shows
  none); more than `stress_drop` (20%) below it is red, no baseline = needs-approval. **load** = 0.8 × baseline,
  **endurance** = 0.5 × baseline in three windows (budget in each + p95 drift ≤ 1.5×), **spike** = 1.5 × baseline,
  judged on recovery after `recover_s`. All from the BASELINE, never tonight's stress (80% of a halved capacity
  passes on a regression). Policy `.olympus/project.json` `"perf": {…}` (keys in `DEFAULTS`, unknown = loud);
  a budget may carry `target_rps`. After a step that broke, the next waits `stress_cooldown_s` (the first live
  run read 600 and 500 req/s as broken straight after an 800 overload; fresh, both held). Jobs: `Olympus-ONODE-Perf`
  `PROFILE=nightly` (budget,stress,load), `Olympus-ONODE-Perf-Weekly` (endurance,spike, Sunday 00:xx). Grafana:
  budget panels filter `profile='budget'`; new Throughput, Capacity-vs-baseline and profile-verdict panels. k6 and
  the app share this laptop: a capacity is for trends, never a production promise. **The machine lock is
  two-sided now** (`environments.machine_use`): every gate's run and every real red-team probe registers as a
  shared use, and `exclusive()` waits for those already running (Jenkins perf #1 began while ONODE-78's gates were
  finishing). `evals/test_perf_profiles.py` (real k6 on a capacity-limited local server + a fake k6 for the
  rules), `evals/test_environments.py` §4b (real processes).
  `evals/test_perf_budget.py` runs real k6 against a throwaway local server; `evals/test_measurement_card.py`.
- **A card that waits on something points at it (13 Nov 2026, `core/blocked_by.py`).** A contract MAY declare
  `"blocked_by": [{"reason", "evidence"}]`; every evidence item is OPENED, no LLM — a file[:lines] in the project repo
  (origin/main, else the card's branch), a card key (KB, else Jira), a commit (`git cat-file`), a URL (< 400). No evidence
  = not known, evidence that does not open = made up; both refused at Prometheus's save (`contract.blocked_by_evidence`,
  under the project's policy) and again at Themis gate 1 (`review.blocked_by_evidence`). Only a contract that declares
  it is asked. Why: MVPIT-85's "blocked on the payment gateway" sent the reader to the merchant account; the blocker
  was a decision at plan.md:586-590 — a sentence like that is never wrong, so only a pointer can be checked.
  `evals/test_blocked_by.py`.
- **A developer can say the contract contradicts what ships, and a contract can declare the delivered unit tests it
  rewrites (16 Nov 2026, ONODE-69, `core/contract_gap.py`).** The card removed `ensureSchema()` and `migrations/`;
  six delivered test files on origin/main read exactly those and the same contract said every delivered test passes
  unedited. Hephaestus kept the old code (a delivered test is the spec), wrote the conflict into his summary, and the
  DoD refused him three times — the round FAILED with the right diagnosis going nowhere. Now a contract declares
  `"modifies": {"unit_tests": {"<test file>": "<what it asserts after this card>"}}` (`contract.unit_tests_on_main`
  at Prometheus's save: a test file that is on origin/main; merged path by path in a revision); the developer's
  first message lists those files as the round's work. And Hephaestus has `report_contract_gap(obligation_ids,
  delivered_tests, reason)` (`tool.contract_gap_evidence`): real obligation ids, test files on origin/main that a
  run of THIS round showed red (the loop records every failing run's red files) and that the contract does not
  already declare. The round ends `↩️ CONTRACT GAP — nothing delivered`; the chain (`_contract_gap_events`) makes
  it ONE `design.requested` for Prometheus with both ways out, and stops for a person on a second gap
  (`MAX_DEV_CONTRACT_GAPS`). Same card: gate 2's minimum is `min(MIN_TEST_CASES, acceptance ids)` — a contract with
  one acceptance id was refused three times for having fewer than three rows. The card took eight chain rounds and
  each later one added a layer: the gap's evidence is the TOOL's own full-suite run on the working tree (his runs
  were piped, cut to 2,300 characters, or of one file — gaps named 2, then 1, then 3 files) and a gap that leaves
  out a delivered test that run shows red is refused; **a test run piped into a filter keeps the test run's exit
  code** (`run_sandbox_command` runs it as two steps — `… | tail -60` had read as "Command Success" and the
  red-first guard refused his source write twelve times); the revision a gap asks for must ANSWER it
  (`revision.answers_developer_gap`, pending gaps in `logs/chain/contract_gaps.json`; a refused patch says nothing of
  it was applied); and a rule REPLACED in place keeps the layer of the rule it replaces
  (`test_obligations.carry_layers` — three re-worded unit rules had become acceptance and got QA rows).
  `evals/test_contract_gap.py`, `evals/test_contract_ids_and_patch.py` §10,
  `evals/incidents/2026-11-16-onode69-contract-vs-delivered-tests.md`.
- **Three ideas taken from outside, 14 Nov 2026 (OLY-47; the user: "find who builds something like Olympus, take
  the three best").** (1) **Mutation check** (Meta's ACH, arXiv 2501.12862; `core/mutation.py`,
  `completion.mutants_killed`): at Hephaestus's DoD a few faults (comparison flipped/loosened, &&↔||, boolean,
  integer +1, +↔−) go into the lines the branch ADDS, the stack's `test` command runs per mutant, a survivor
  refuses completion ONCE per round with each named (file:line, was, bug), then rides the PR as a comment (an
  equivalent mutant can never be killed). A position inside a string/template/comment is skipped by the file's
  parse (tree-sitter / tokenize) — the first real run, ONODE-50, reported HTML/CSS in a template literal as 4 of
  5 survivors; after: 7/8 killed and the one survivor genuine (`months <= 11` → `< 11`: no test checks the 11-month
  boundary). ONODE-46: 7/7. ~80 s per round on node-ts (`MUTATION_MAX` 8, `MUTATION_TIMEOUT_S`). Since 15 Nov the
  survivors are the round's WORK: the SAME faults are re-run at the next task_complete (a kill is measured; a line
  the fix changed is `gone`, never a kill), up to `MUTATION_TRIES` (2) refusals, each naming the function and the
  boundary to test; and code the branch now CALLS is mutated too (`MUTATION_REACHED_MAX` 4, depth 2, a name
  defined once in the repo's source), judged by the whole suite — ONODE-56 (buy.ts dropped its pricing copy for
  `quotePass`) read 0/0, now 4/4 in `discountForMonths`; a weak test there leaves 4/4 survivors. Judging reached
  code by the branch's own tests alone was tried and dropped: every caller of a helper main already pins would
  have had to re-test it. Policy id as
  usual (advisory = PR comment only). `evals/test_mutation.py`. (2) **Card text is fenced** (Microsoft
  spotlighting, arXiv 2403.14720; ChatDev's malicious-agent scenario hit 71% attack success; `core/untrusted.py`,
  `tool.untrusted_fenced`, a PLATFORM INVARIANT): get_jira_issue / ask_apollo / read_card_mockups answers and
  Themis's judge prompt carry the card between markers saying people outside the run wrote it; delimiting, NOT
  datamarking (agents copy error strings verbatim); an agent-protocol `{"action": …}` inside is broken with a word
  joiner so an echo can never run; instruction-shaped text is flagged into `logs/security/injection_flags.jsonl`
  (0 flags over the KB's 1,593 real ticket chunks — the first draft flagged "POST /check-password" and Olympus's
  own "System Prompt" cards). `guard_runtime.run_tool` keeps `raw_output` when a hook changes `output` — code that
  PARSES a tool's answer reads it (Prometheus's card literals would have gone silently empty). The containment is
  still role tools + dangerous-command + no-push-to-main. `evals/test_untrusted_fence.py`. **Memory is fenced too** (26 Dec 2026, after "Memory Is Not
  Permission", arXiv 2612.40629): the lessons and finished-round sections of a fresh round's first message and every
  recalled fix go through `untrusted.fence_memory` — a record of OTHER rounds that grants no tool, path, target,
  command or value, action keys broken, instruction-shaped text flagged (`memory:<source>` in injection_flags.jsonl).
  A refusal quotes card text and a helpful fix is shared across projects, so card text could otherwise reach another
  card's round unfenced. A lesson of a guardrail the registry no longer has is not shown. Olympus's sensitive
  arguments (Ares's target, Hermes's deploy, the Liquibase changeset, pushes) are chosen by code, not by the model.
  `evals/test_memory_fence.py`. (3) **Lessons from
  refusals** (experiential memory — Reflexion, IBM trajectory memory arXiv 2603.10600, ERL arXiv 2603.24639 —
  without an LLM, because every refusal is already a guardrail's own words; `core/lessons.py`): each LangGraph turn
  writes the refusals it produced (one row per bulleted rule, case parts folded into a signature) to
  `logs/lessons/refusals.jsonl`; a FRESH round's first user message (`loop_graph.with_lessons` — four agents build
  their system prompt at import, so it is not a prompt section) gets the top `LESSONS_TOP` (5) rules that refused
  this agent on ≥2 cards of this project, ranked by cards and recency, each in its latest words. Backfilled from
  `logs/history` (`python -m core.lessons --backfill`, idempotent; `--agent Athena --card ONODE-60` shows a brief):
  1,284 rule-refusals, e.g. Athena's "Covers only unit ids" 131× on 10 ONODE cards, "Post-Assertions not scoped"
  114× on 8. Advice; the guardrails still refuse. `LESSONS=0` off. `evals/test_lessons.py`.
  **It reached no live round until 15 Nov:** every loop names itself in lower case (`run_loop(agent="athena")`), the
  log says "Athena", and the eval used one spelling on both sides. `lessons.who()` is the one spelling now; the
  eval drives the loop as agents do.
- **What FINISHED rounds did — the success half of that memory (15 Nov 2026, OLY-47, `core/worked.py`).** After IBM's
  three kinds of tip, read off the record with no LLM (a fact is what a tool answered): **strategy** = the files this
  agent's finished rounds on this project read and the commands that exited 0 for them, each counted by CARDS (≥3;
  a file named after a card folds to `tests/<KEY>.spec.ts`; a file no longer on origin/main is dropped; shell
  plumbing and piped commands are not counted — a pipe's exit code is its last program's); **optimization** = commands
  that failed on ≥2 cards and never exited 0; **recovery** = for each rule, the tries a round needed before the same
  action was accepted, or that it ended still refused — it rides the rule's line in the lessons brief. Each turn is
  recorded in `logs/lessons/worked.jsonl` (`loop_graph` node → `worked.observe`, the verdict → `round_end`; finished =
  Done with a result that is not ❌/BLOCKED/NOTHING TO DELIVER) and a FRESH round's first message gets the section
  after the lessons. A round is recorded only when its LLM calls are (`history_recorder.recording`), so an eval's
  scripted round on a real key writes nothing. `python -m core.worked --backfill` (827 history files → 4,276 rows),
  `--agent Hephaestus --card ONODE-60` (the brief), `--costly ONODE` (rules ranked by tries lost — a rule that takes
  four tries has a message that does not teach). `LESSONS_WORKED=0` off. The first read changed three things: the
  chain's task said "run pytest" to every stack (`python -m pytest -q` failed on 4 ONODE cards, never passed) — now
  "run the project's tests"; Athena's `read_file`/`list_files` were refused 68× for `path=` — now an alias
  (`ARG_ALIASES`); Hephaestus read `.olympus/gates.json` on 22 of 22 cards — `git_setup_workspace` now names the
  repo's declared checks in its answer. **Only the round's OWN card folds (24 Dec 2026, ONODE-94):** every card key
  had folded into one `<KEY>`, so the brief told Athena "test_designs/<KEY>.csv (17)"; she opened twenty other cards'
  CSVs one per turn and hit max_steps without a row. A file named after another card is no longer counted, and the
  brief writes this card's key in place of `<KEY>`. `evals/test_worked.py`.
  **The detail arrives when the round struggles (20 Dec 2026, after REM, arXiv 2610.27377: compact memory up front,
  the costly detail withheld until the agent is seen struggling, evicted after one exposure — 27.6% vs 24.9% at 17%
  lower cost; dumping it up front did not help).** When a refused action is then accepted, `core/worked` writes a
  `fix` row: what the accepted call changed from the last refused one (test rows row by row — left out, added,
  retired, field old → new; other arguments as a line diff, a reply's fenced block counted; a call on another
  target is not a fix). `guard_runtime.run_tool` → `_recall` appends a rule's recorded fixes (newest first, one per
  card, two at most) to its `LESSONS_JIT_AFTER`-th (2) refusal in the round, once per rule per round (the guard
  state remembers across a resume); `lessons.items` never reads that note as a rule. Backfill: `python -m
  core.worked --backfill-fixes` (idempotent; 274 fixes over 1,224 recorded rounds). Why: ONODE-80's Athena sent the
  identical refused save three times. `LESSONS_JIT=0` off. `evals/test_recall.py`.
  **Only proven fixes are shown, and a fix that helps is shared (20 Dec 2026, after S-Code, arXiv 2612.07455: an
  experience reaches later sessions only once approved; a shared skill once evaluators other than its publisher
  report on it).** A fix counts only from a round that finished well (`worked.is_verified`: the round's last
  verdict; a mined fix carries its file's own end as `verified`). Every recall is judged by what follows
  (`record_outcome`): the next call of the same action accepted = `helped`, refused for the same rule again =
  `missed`. A fix that helped on `SHARE_AFTER` (2) OTHER cards is shown to every project and agent meeting the rule
  (marked "shared across projects"); one that missed `DISCREDIT_AFTER` (2) times and never helped is no longer
  shown; a fix that has helped ranks first.
  **REM's numbers (21 Dec 2026):** every opening of the gate is a `recall` row (`shown` with the fix cards, or
  empty = the agent struggled and the record had nothing — the coverage gap), and `python -m core.worked
  --recall [PROJECT] [--days N] [--json]` reports opened / shown / empty / helped / missed / no verdict,
  help rate and coverage, per rule and per fix card, against the BASELINE from the record before REM
  (`REM_SINCE`, 20 Dec): of the rounds that met a rule a second time, how often the very next try passed
  (pass with tries == 2 over pass/stuck with tries ≥ 2) — 42 of 159, 26%, the rate a recall must beat.
  First live verdict: ONODE-88's Athena, "Covers only unit ids", helped (that rule's own baseline 4/15).
  **The two costliest rules, read round by round (16 Nov 2026):** `--costly` prints the day a rule last stood in the
  way and takes `--days` — a repaired rule keeps its old cost in the window. *Fake oracle* (49 tries): replaying the
  12 refused saves on record through the detector left 4 refused, 3 of them wrongly — an allow-list
  (`if vehicle not in ("car", "motorcycle"): return None`) read as a lookup key; ONODE-29 rewrote its validation
  twelve times. An allow-list is validation now (`_lookup_keys`: `not in` ≥2 constants, a branch that only refuses),
  and the refusal quotes the source lines it rests on (`key_lines`/`answer_lines`). **A column's CHECK vocabulary is
  not a looked-up answer (24 Dec 2026, ONODE-94):** the card was WHICH payment_attempts row each path writes; the
  oracle computed price and status and wrote outcome 'SUCCESS'/'DECLINED'/'UNAVAILABLE'/'MISMATCH' — exactly the
  values `payment_attempts_outcome_check` allows — and was refused four times, round BLOCKED. Now values of a
  `CHECK (<col> IN (…))` in the project's delivered changelog (`migrations.check_vocabulary`, origin/main of
  Prometheus's clone) or in the contract's own `schema_changes` are exempt at Prometheus's save and Themis gate 1; a
  prose mention is not. `evals/test_fake_oracle.py`. *Covers only unit ids* (61 tries):
  "drop this row" said nothing for a DELIVERED row, which is judged even when not sent and stays when left out
  (ONODE-46, four identical refusals); the text now says which kind of row it is and that a delivered one leaves only
  with `{"CaseID": …, "retire": true}`. `evals/incidents/2026-11-16-costly-rules.md`.
  *This save rewrites DELIVERED rows* (52 tries; all 32 rounds read): in 23 Athena had re-typed the delivered file
  (≥5 delivered rows CHANGED), in 27 the scope check came only after validation refusals on rows she could not
  touch (ONODE-23: six), and "reproduce those rows EXACTLY" made them drift. Now her first message says the card's CSV is
  on origin/main and what may change (`_delivered_brief`, after a refs-only fetch); a refused save reports scope and
  validation together and puts the out-of-scope rows back as delivered in the draft (`_restored_draft`), so the next
  save carries only her own rows; and a round with nothing to add may end "NOTHING TO DELIVER" without a refused save
  only when the delivered CSV cites every acceptance id (`_delivered_stands`). Of the 32 rounds 18 saved, 5 were cut off, and 9
  handed it back (BLOCKED naming the rows the contract must declare) — the rule working. `evals/test_amend_one_report.py`,
  `evals/incidents/2026-11-16-retyped-delivered-csv.md`.
- **A rule that is date arithmetic states its dates (16 Nov 2026, ONODE-58).** The first card fired after the
  lessons work — "expires_at = created_at + months calendar months" — passed gate 0, got both briefs, and ended
  BLOCKED in two minutes: the structure gate refused every worked example for containing an absolute date (a
  PLRS-25 rule from when every example became a QA row). Now `_validate_contract` refuses an absolute date only in
  an example the contract puts at ACCEPTANCE (`_example_reaches_qa`; a worked example is the unit layer by default,
  where the test pins the clock), and `_check_oracle_clock` refuses a `rules_code` that reads the wall clock
  (`datetime.now()`, `utcnow()`, `date.today()`, `time.time()`) — `now` is an example input. Prometheus's skill
  says so, and sends a rule only a fixed calendar date can show (month-end, leap year) to `unit`: Athena's gate
  still refuses absolute timestamps in a QA row. `evals/test_date_examples.py`,
  `evals/incidents/2026-11-16-onode58-dates.md`.
- **One card, end to end, on one page (30 Dec 2026, OLY-64, `tools/trace_card.py`).** `python -m tools.trace_card
  <KEY> [--out PATH]` writes a requirement traceability matrix as ONE self-contained HTML file (no script, nothing
  fetched; default `logs/trace/<KEY>.html`): the card (Jira, else the KB) → its contract's obligations with their
  layer → the CSV rows on QA origin/main that cite each in `Covers` → each row's TestScript (GitHub line link) and
  TestRun history from the KB → the PRs carrying the key → the red team's rounds and findings. Every acceptance
  obligation is covered / failing / a GAP; unit and inherited ones are folded. No LLM, read only; card and row text is
  escaped (outsider-written). Made for showing a person "requirement X was tested, how, and did it pass" without five
  tools. ONODE-72: 58 obligations, QA 20/20 covered, 21/21 pass. Run it from the main checkout (the security logs are
  read relative to the code). **What was delivered, how it answered, and what it cost (31 Dec 2026):** the page also
  shows the card's approved screenshots (QA origin/main `baselines/*/<KEY>-<CaseID>.png`, empty margins trimmed,
  embedded) in a gallery and in each test case; the LLM cost per agent (`agent_token_usage` for the card ×
  `MODEL_RATES_JSON` — a model with no rate is named and left out of the USD, never guessed); and with `--evidence` it
  RUNS the card's Playwright specs now against the deployed QA stack (Olympus's regression clone at origin/main, clean
  tree only, json reporter to a temp folder — nothing reaches the KB or results/) with `--trace on`, and every test
  case shows the HTTP calls its test made: method, path, status, request and response bodies (`trace_calls` reads the
  trace zip; MockServer control calls left out). ONODE-72: 21/21 live, 22 calls, $0.044 plus Prometheus's
  deepseek-reasoner, which has no rate. `evals/test_trace_card.py`.
- **One place to look (31 Dec 2026, OLY-65).** The gateway (http://127.0.0.1:8100) serves three pages behind one tab
  bar: **Live** (`/monitor`, as before), **Cards** (`/cards` — every card the chain worked on, per project, newest
  activity first: Jira status, QA tests pass/fail, LLM calls, cost, a link to its trace page) and **Dashboards**
  (`/dashboards` — every Grafana dashboard read from `grafana/dashboards/*.json`, described by its own JSON
  `description`, and Jenkins's jobs with their last build, from Jenkins's API, else `jenkins/host/jobs`). `/trace/<KEY>`
  serves `logs/trace/<KEY>.html`. The card list is ONE module, `a2a/cards.py` (a card = LLM calls in
  agent_token_usage or test cases in the KB, a Jira-shaped key, project not in KB_RETIRED_PROJECTS), read by the gateway
  and by `tools.trace_card --refresh`, which the KB sync round runs every round (step `trace`): it rewrites the pages
  that are missing or older than the card's newest activity, `TRACE_REFRESH_MAX` (15) per round, never with
  `--evidence` (that drives the QA stack — a person's command). `a2a.cards.price` is the one price formula (the token
  panels and the trace page). Grafana panels are linked, not embedded (embedding needs Grafana's anonymous access — a
  person's call). `MODEL_RATES_JSON` was set the same day to DeepSeek's OFF-PEAK flash price (0.15 / 0.003 / 0.6; peak
  is 2×), with `deepseek-reasoner` billed at flash — it is not on DeepSeek's price page (the user's call). The gateway
  reads the rates at `docker compose -f docker-compose.a2a.yml up -d gateway`. `evals/test_cards_hub.py`.
- **A home page for every role (31 Dec 2026, OLY-66, `a2a/hub.py`).** http://127.0.0.1:8100 opens `/home`: what waits
  for a person, what is in flight, the headline numbers, with a role switcher (everyone, executive, PO/BA, QA, dev,
  ops, security, newcomer) that changes what is shown. "Waiting for you" is only records Olympus already keeps —
  `logs/chain/paused.json`, unacknowledged `daemon_incidents.jsonl`, findings held for a person (refuted, or triage
  primitive/unclear), a card whose newest verdict is gate 0's refusal, and PRs labelled needs-human-review (open) /
  ai-merged (one queue item) / review-problem. GitHub needs a token the gateway does not hold, so the KB sync round
  writes `logs/hub/github.json` (step `hub`, `python -m a2a.hub --github`). "In flight" = a card with chain events in
  the last 7 days that is not finished on the board; its stage is its newest event (`hub.EVENT_STEP`), its blocker a
  record (paused chain, PR for a person, red QA, approved-not-merged where gate 3 is not auto) or silence past 2 h
  (stalled, never a made-up reason). Bus timestamps are the emitting process's local time. Agents keep their Greek
  names with the job in brackets (`hub.ROLE_NAMES`). Every page links `/theme.css` (warm grey + sage, Anuphan; the
  user chose it 31 Dec after the dark/gold look read as generated) — a page that grows its own `:root` fails
  `evals/test_cards_hub.py`. The Live page lost the retired merge watcher's chip. Every item has a button to where a
  person acts (1 Jan 2027: the ai-merged queue had none) — the review queue page with each PR linked, the card on the
  board (`JIRA_URL`, the address only, passed to the container), the PR, the trace page. `evals/test_hub_home.py`.
- **Signing in to the gateway (2 Jan 2027, OLY-71, `a2a/auth.py`).** Port 8100 is open on the LAN and every page and
  POST answered anyone. Sign-in is GitHub (the user's choice; a GitHub App's or OAuth App's web flow, used only to read
  `GET /user` — no GitHub token is kept, the gateway signs its own 12 h cookie). `GATEWAY_OPERATORS` (GitHub logins)
  may POST — emit events, clear the monitor; `GATEWAY_VIEWERS` read (`*` = any GitHub account; empty = operators only);
  a program reads with `Authorization: Bearer GATEWAY_SERVICE_TOKEN` (Apollo's get_olympus_status → /home/data,
  `settings.GATEWAY_SERVICE_TOKEN`), never writes. On when `GATEWAY_GITHUB_CLIENT_ID` is set (`GATEWAY_AUTH=off` to
  force off); on without a secret or an operator refuses to start. A POST must come from the gateway's own page
  (Origin/Referer), the GitHub webhook must carry a valid `X-Hub-Signature-256` (`GATEWAY_WEBHOOK_SECRET`; none = refused),
  `/health` and `/auth/*` stay open, and every change, refusal and sign-in goes to `logs/gateway/audit.jsonl`. A name
  removed from the lists loses its session at once. Callback `<GATEWAY_PUBLIC_URL or this host>/auth/callback`. The
  compose passes only the `GATEWAY_*` names. `evals/test_gateway_auth.py`.
- **Ask Apollo from any page (1 Jan 2027, OLY-68, `a2a/ask.py`, `a2a/ask.js`).** Every gateway page — home, Live, cards,
  dashboards, each trace page (the box is added as the file is served) — has an "ถาม Apollo" button. The question goes
  with the asker's role (the home page's switcher), the project and what the page shows (its visible text, or the
  page's own `window.olympusAskContext()`), fenced for Apollo (outsiders wrote the card titles on it). The answering
  guide per role is `a2a/ask_roles.md` — words, not code. The service runs on the HOST at 127.0.0.1:8091 (`python -m
  a2a.ask`; the watchdog starts it when `/health` does not answer, `ASK_SERVER=0` off): the gateway holds no LLM key
  and its port 8100 is open on the LAN, so the page calls the host directly and nothing can be asked from another
  machine. Only the gateway's origin, JSON only (no preflight-free form POST from another site), one question at a
  time, every question logged to `logs/ask/asked.jsonl`. Asked from a page Apollo only reads (`APOLLO_READ_ONLY=1`,
  `tool.ask_read_only`: its sync tools are refused). Apollo gained `get_olympus_status` (the home page's own data:
  what waits, what runs and since when — `core/olympus_facts.py`), `explain_olympus` (the paragraphs of CLAUDE.md and
  every role.md that match, with `file:line`; Thai words for Olympus's parts are mapped to the docs' English), and
  its SQL now reaches gate_verdicts, security_findings, perf_runs, vuln_* and project_daily_metrics.
  Same day, asked "what was the last failing run about", Apollo looked only at the current (green) state and said no
  failure was on record: Postgres then kept ~1000 case rows (about 3 regressions), the KB keeps every
  run (468) and every failed case's error on its EXECUTED edge. `get_recent_failures` reads the KB's failed runs (cases by card, their errors, when green again),
  their error text while Postgres still has it, and what merged on the project's main in the 90 minutes before — a
  lead it names as such (the newest: 26 Dec, 19 red two minutes after PR #115, its errors "violates foreign key constraint …_quarantine_fkey"). The ask
  service tells Apollo to look with the tool that keeps a record before saying it does not exist.
  Given the errors, Apollo still called the foreign-key error "setup or environment": the tool now reads the database
  objects an error names in quotes (`olympus_facts.named_objects` — a constraint, trigger, function, index; a table only
  when nothing more specific is named) and asks git which commit on main brought each in (`git log -S`), printed as
  EVIDENCE above the cases — for 26 Dec, ONODE-102's design commit.
  Same day (user): an answer to a question about the PAST that says a thing is not there, from a round that opened
  no record tool (`ask.RECORD_TOOLS`; get_olympus_status is NOW), is sent back once naming the tool to look with
  (`completion.looked_before_absent`, `ask.looked_gap`; a failure question needs get_recent_failures); a question
  about now is not judged. Each answer carries an id and 👍/👎 (a 👎 may say what was wrong) →
  `logs/ask/feedback.jsonl`; `python -m a2a.ask --feedback` lists every 👎 with its question and answer.
  **Test history in Postgres = 180 days** (`TEST_RESULTS_RETENTION_DAYS`, user 1 Jan 2027; it was the newest ~1000
  case rows across all projects = three ONODE regressions, so Grafana's trend had three points). `python -m
  tools.backfill_test_history [--apply]` refills it from the KB (insert only). `evals/test_test_history_retention.py`
  runs on a scratch database it drops.
  `evals/test_ask_apollo_hub.py` (the service over real HTTP, Apollo faked).
  **The QA dashboard chooses what it shows (1 Jan 2027).** Grafana "Olympus QA Overview" has Project and "Test runs
  from" selectors (multi, All by default); every panel follows them, latest-run panels count only the chosen
  projects' cases, and the trend is a time series per source on the dashboard's time range. History is never
  removed to tidy it (user: used for real, not a demo). Cycle time / velocity come from `jira_status_history`, which
  nothing had updated since March: every KB sync round now runs `tools.sync_status_history --since-hours <its own
  lookback>` (step `cycle`, Jira `status CHANGED AFTER`; `--project P` backfills, skipping the KB's own
  `<KEY>-DESIGN/-DEPLOY` rows), and the view carries `issue_type` + `is_subtask` (parent is not an Epic) so the panels
  count stories. ONODE does not estimate, so velocity shows cards done per week beside story points.
  Cycle time = first In Progress → the FIRST Done after it: the SCRUM→OLY move (11 Nov 2026) set every moved card
  back to To Do and Done again, and "last Done" read one-day cards as 330 days. DECO and MVPIT move cards To Do →
  Done directly, so they have no cycle time to show.
  `evals/test_status_history_sync.py` (scratch database, Jira faked).
- **Every gate's verdict is recorded by engine, on the artifact it judged (21 Dec 2026, OLY-51, `core/gate_verdicts.py`).**
  From the morning brief's reading of arXiv 2511.16708 (specialist LLM reviewers add ~0.03 bits beyond the
  correctness one; the reviewer that runs the code is the one that works). Read from the code first: gate 0 is
  machine only; gates 1/2 are DECIDED by machine checks and the LLM only advises after they pass; gate 3 =
  repo gates (reject in every mode) + rules-as-code + the LLM reviewer, who decides. Each verdict → one row
  (`logs/gates/verdicts.jsonl` + Postgres `gate_verdicts`): gate (gate0 / gate1-pre = Prometheus's publish-time
  run / gate1 / gate2 / gate3), engine (code | llm), check, verdict, blocking, reasons, artifact FINGERPRINT
  (contract / CSV rows / diff / card text), round_no (nth distinct artifact of the card at that gate), run_id,
  mode. Themis's `_logged` decorator records each review (the advisor's own verdict too, `_advice`, dropped from
  the result after); `on_code_ready_review` records the repo gates on the same diff; `card_readiness` gate 0.
  `python -m core.gate_verdicts [P]` = per gate and engine, and on artifacts BOTH engines judged: rejected by
  code alone / LLM alone / both (unique catch) and flips (one engine, one artifact, both verdicts = noise).
  `--backfill` reads `logs/themis` (engine inferred from the machine paths' own summaries, marked backfilled).
  Recording never changes a verdict; an eval's verdicts stay out unless it names `GATE_VERDICTS_DIR`
  (`_is_eval`: gate 0 decides before any LLM call, so the lessons' "an LLM call was recorded" test does not
  fit). Nothing is demoted on these numbers yet — that waits for data. `evals/test_gate_verdicts.py`.
- **Which guardrail refused is recorded, and a quiet one is a question for a person (21 Dec 2026, OLY-52,
  `core/guard_fires.py`).** From the morning brief's reading of Anthropic's "Political Economy of Multi-Agent
  Governance": rules are added in >1 in 5 subagent sessions and removed in ~1 in 100. Olympus's registry went
  48 → 119 guardrails in seven weeks and none was ever removed, and no refusal said which guardrail made it.
  Now every refusal at a point that knows its id is one row in `logs/lessons/guard_fires.jsonl` (gid, outcome
  block | advisory | rewrite | note, agent, card): `guard_runtime.run_tool` (every hook), `file_ops._policed`
  (write guards), Prometheus's `_policy_gate`, Hephaestus's `_dod_policed` + `_fired` (repo gates, unit
  obligations, mutants, PR), gate 0, gate 2's advisor round, Themis's machine rejects (`review.design/tests/
  code`), Athena's save (`artifact.test_rows` as a whole — her sub-validators are not told apart yet —
  and `tool.amend_scope`). `python -m core.guard_fires [--days N]` sorts all 119: firing · dormant (measured,
  quiet in the window, and the record covers the window) · too early · quiet invariants (`policy.INVARIANTS`
  = insurance, never a removal candidate) · not measured (68 on day one: they refuse inside their own code
  with no id — add `guard_fires.fired("<id>")` at the refusal when you next touch one). The record starts
  21 Dec 2026 (no history carries ids), so nothing can be called dormant before ~20 Jan. Nothing removes or
  relaxes a guardrail; that stays a person's PR. `evals/test_guard_fires.py`.
- **Gate 0: a card is ready before any token is spent (15 Nov 2026, OLY-47, `core/card_ready.py`, `review.card_ready`).**
  After Augment's ticket quality gate. Themis's `card_readiness` runs in `on_design_requested` before Prometheus, on a
  card's FIRST design round only (not a revision, an Aegis fix card, or a card with a published contract). No LLM: the
  card is read by meaning slots, Thai or English words at the start of a line (ONODE's early cards have no markdown
  headings) — `what` (enough text), `done` (acceptance / done when / worked examples / Given-When-Then / ≥2 `→`
  examples / ≥3 items under a Wanted section), `scope` (out of scope / ห้ามเปลี่ยน / ไม่แตะ …), a bug's `now` — and an
  open question (TBD, ยังไม่รู้ …) blocks. Not ready (enforce) = the chain does not start and the card gets a comment
  saying what to add; advisory = the comment and the chain goes on; Jira not answering never blocks. A team sets
  `.olympus/project.json` `"card_ready": {"requires": [...], "words": {slot: [...]}, "min_chars": N}`.
  Calibrated on every real card: ONODE 31/31 ready (the chain built them), MVPIT 88/89. `python -m core.card_ready
  <KEY>` shows the verdict without posting. `evals/test_card_ready.py`.
- **What QA proves is what QA can reach (24 Dec 2026, the user's choices after ONODE-94/95, `evals/test_qa_reach.py`).**
  (A) An error a contract restates "UNCHANGED from <KEY>" where that DELIVERED card declares the same status and
  detail is `inherited` (`test_obligations.inherited_errors`, stamped into the contract at Prometheus's save and
  re-derived at Themis gate 1): neither this card's unit nor its QA obligation — the owner's rows and tests are on
  main. ONODE-46 had re-proven 12 such errors in 24 rows, ONODE-61 13 in 26; ONODE-94 (its own behaviour unit-only)
  had 19, and its test designer read twenty delivered CSVs to copy them and ran out of steps. A designer who wants one
  proven again sets its `test_layers` to `acceptance` or `unit` (writing the default `both` out does not pin it —
  ONODE-94's revision re-typed its layers that way and got eight acceptance ids back). (B) A card whose endpoints are ALL non-HTTP (SCRIPT) may not leave at
  acceptance a rule that names no `METHOD /path` (`off_interface` inside `not_on_qa` → `contract.acceptance_on_qa`;
  a forced move does not count against `revision.acceptance_kept`; test-maintenance cards untouched). (C)
  `artifact.rows_reach_the_interface` (Athena's save): a row expecting an HTTP answer calls an endpoint some
  contract declares or names, or the deploy's health route; no call / an invented route is refused (a 404/405 probe
  of an unknown path may). Over all 449 delivered ONODE rows it flags exactly ONODE-95's ten disputed ones.
  (D) A FIRST design with no CSV on QA main may not put rows in `modifies.cases` (`_own_cases_exist`, contract
  structure): ONODE-96 amended ONODE-16 TC-015 but declared it as its own case, was not seen as test maintenance, and
  the developer's app-repo diff was refused twice at gate 3; another card's row goes in `modifies.cards`.
  (E) Gate 3 judges a test-maintenance card's app-repo PR by machine (`review_code`, before rules-as-code):
  contract (and test) files only = APPROVE, an application file = REJECT named — the LLM had looked for
  test_designs/ONODE-16.csv in the app diff and handed ONODE-96 to a person.
  (F) A test-maintenance card is also one with `modifies.cards`, no acceptance id of its own and only test designs
  / specs in `files_to_touch` (`amend_scope.is_maintenance_card`): ONODE-96/97's designers listed the HTTP endpoints
  the amended rows call as the card's own, and the tester stopped for want of the card's own CSV. Over the delivered
  ONODE contracts it names exactly the six maintenance cards (38, 40, 48, 64, 96, 97).
  (G) `revision.notes_follow_rules` (Prometheus's save): a note carried UNCHANGED from the published contract
  may not cite an obligation the revision re-words or retires — ONODE-94 r11 re-worded B6 ("one row per gateway
  CALL") and kept "TC-022 is exactly what B4/B6 require, no test-design change needed"; the designer read the note.
  (H) `artifact.counts_see_every_call` (Athena's save, `_validate_shared_key_counts`): a row whose Steps make ≥2
  calls and counts a table narrowed beyond its key (`WHERE txn_id = … AND outcome = 'MISMATCH'`) also counts that
  table by the key alone — ONODE-60 TC-022 counted only the MISMATCH row while `updateOutcome` rewrote every row
  of the txn_id (node-demo#113). Over 982 delivered rows it names one other (ONODE-12 TC-004, untouched rows are
  not judged).
  (I) `tool.no_own_suite_without_rows` (Artemis, before a write): a card that expects no CSV of its own
  (`amend_scope.no_own_suite`: test maintenance, measure-only, every own obligation unit or inherited) may not
  write a suite file named for itself (`suite_files.suite_card`). ONODE-96's tester wrote a placeholder
  `ONODE-96.spec.ts`, had no verb to delete it, spent ~25 turns on it and shipped it as a second TC-015 — the KB
  coverage check reported it every round. Refused before the file exists.
- **An item QA cannot induce goes to `unit` in `test_layers`** (Prometheus skill): a fault-only
  error ("the database raises"), a rule about code structure ("the DB is injected"), anything that
  needs an environment QA does not run. Otherwise the Covers gate demands an acceptance row nobody
  can write (ONODE-10: "drop the passes table during the call").
- **Gate 3 auto meets a conflicting branch (since 7 Nov 2026).** ONODE-29 r6: Themis approved PR #35, GitHub
  said "merge conflicts" on the card's own `.olympus/contracts/ONODE-29.json/.md` alone (the revision branch
  was cut from a stale main), and the chain paused "merge manually". Now `_resolve_contract_conflicts`
  merges origin/main into the branch: a conflict in THIS card's contract files resolves to the branch's
  version (a revision is newer by construction), the merge is pushed and `gh pr merge` retried once; a
  conflict anywhere else aborts, names the files, and the approved-but-unmergeable PR becomes `code.rejected`
  for Hephaestus (rebase) — any other merge failure stays `code.approved` for a person.
  `evals/test_gate3_merge_conflicts.py` (real git on a temp remote).
- **The human side of the review: a queue (10 Nov 2026).** `python -m tools.review_queue collect` reads every PR still labelled
  `ai-merged` (title, diff size, files, the Olympus merge record) and scores its risk with reasons (an order to read in, never a
  verdict); the person reads and decides on a claude.ai page, https://claude.ai/artifact/4cWxCuWWADySwjLiy4Nde2 (db: `prs` written
  by Claude, `reviews` by the page, `meta/sync`). "sync คิวรีวิว" = Claude reads `reviews`, runs `tools.review_queue apply`
  (reviewed: the label is removed; problem: the note is commented + `review-problem`, a fix card stays the person's call), marks
  them applied, then re-collects and rewrites `prs`. Found while building it: every agent PR body and commit message had been cut
  to its first line by `shell=True` on Windows; now `git commit -F` / `gh pr create --body-file` (`evals/test_git_messages.py`).
- **A dead daemon is restarted and announced (10 Nov 2026, `tools/daemon_watchdog.py`).** The KB sync daemon died
  6 Nov 03:47 and was found by hand four days later (no Jira/status/code sync, no drift check, no security nightly;
  the yellow "offline" chip on /monitor was the only sign). Task Scheduler `Olympus-Daemon-Watchdog` runs the
  watchdog every 15 min (`--install` registers it; no session owns the daemon any more): no live lock holder = down,
  alive but no state write for `WATCHDOG_STALL_ROUNDS` rounds = stalled (tree killed) → started detached, the
  incident goes to `logs/daemon_incidents.jsonl` + a Windows notification, and the project's SessionStart hook
  (`--brief`) tells every new Claude session until someone runs `--ack`. The daemon catches up by itself: the
  jira and code steps look back to that step's last SUCCESS (`run_kb_sync.lookback_for`, `last_ok` in the state,
  capped `KB_SYNC_MAX_CATCHUP_H`), not a fixed 2 h. `evals/test_daemon_watchdog.py`.
  **Since 11 Nov 2026 the rounds can be a Jenkins job on a node that IS the host** (`KB_SYNC_SCHEDULER=jenkins`):
  `python -m tools.jenkins_agent setup` applies `jenkins/host/node.xml` (node `windows-host`, label `olympus-host`,
  EXCLUSIVE) and `jenkins/host/jobs/*.xml` — `Olympus-KB-Sync` (H/30, `run_kb_sync.py --scheduled`: probe only when
  due from the state file, exit 0 green / 3 UNSTABLE drift-or-probe / 1-2 red) and `Olympus-Security-Nightly` (H 2,
  `--security-nightly`, marks the day). Jobs run in THIS checkout via `OLYMPUS_HOME` from the agent's environment —
  never a container copy (Olympus-QA-Sync's job-level `EMBEDDING_MODEL=nomic` drifted 7 weeks). The agent
  (`tools/jenkins_agent.py run`, secret fetched per start, passed as `@file`) is what the watchdog keeps alive in
  that mode; the rounds are only watched (`late` = alarm once per outage, nothing started).
  **What a round starts outlives the build (1 Jan 2027, OLY-67, `core/detached.py`).** Jenkins kills every process
  that carries the build's cookie (`JENKINS_NODE_COOKIE`, `BUILD_ID`) when the build ends, whatever process group or
  job it breaks away into: ONODE-110's vuln fix chain, started by the round at 04:58 on 31 Dec 2026, died at
  05:00:15.7 — the millisecond KB-Sync #1985 finished — and the home page showed it silent for 30 h. The vuln fix
  chain, Ares's proof and a paused chain's resume now start through `detached.spawn`, which leaves those variables
  behind. `evals/test_detached_outlives_build.py` (a real child).
  Restarted the same morning, ONODE-110's developer wrote nothing in 52 steps, for two reasons of Olympus's own: the
  CONTRACT-ONLY REVISION note ("the card's code is already delivered on main — do NOT re-implement it") fired on a
  FIRST round, whose branch also carries only the contract Prometheus published (ONODE-107 got it too) — it now fires
  only when the card's contract is already on origin/main; and ~25 `run_command`s, each the last plus one more
  identical clause, were never "the same call" — `RepeatedCallGuard` now counts repeated clauses of a command and
  repeated lines of an answer once. `evals/test_cross_card_amend.py` §10, `evals/test_repeat_call_guard.py`.   The agent has its OWN scheduled task `Olympus-Jenkins-Agent` (`python -m tools.jenkins_agent install`, a person
  runs it once): at logon + every 5 min (ignored while running), restart on failure, no time limit; the watchdog
  starts that task instead of a child of itself — as its child the agent sat in a job object and a Claude app
  restart killed it (11 Nov 2026, 17:15). `evals/test_jenkins_host.py`.
  **Jenkins down is not "agent down" (24 Nov 2026).** The laptop slept (low battery 21 Nov, an app's request 22
  Nov); after it woke, Docker Desktop — and the Jenkins container in it — stayed down an hour, and the watchdog
  logged "jenkins_agent DOWN, last round never" seven times while every start died on the agent.jar download.
  Now a start waits for the controller (`jenkins_agent.wait_for_controller`, every 30 s, holding its lock); the
  watchdog asks the controller FIRST and an outage is ONE `jenkins_controller` incident (Docker state, what it
  did, `recovered` + `down_s` when back) with no agent restart or late-round alarm on top (none for an hour after
  it recovers either); Docker Desktop is started when it is not running (the user allowed it) — never a container
  a person stopped.
  **A live agent process is not a connected node (14 Dec 2026, OLY-50).** On 7 Dec the channel died (ping timeout),
  java logged "onReconnect operation completed" and hung for five days holding the lock; the watchdog said "up" every
  pass and no host build ran. Now java runs with `-noReconnect` (a dead channel ends it; `run()` returns non-zero so
  the task's restart-on-failure starts a fresh agent), and the watchdog asks Jenkins about the NODE behind a live
  agent (`node_pass`, past `WATCHDOG_AGENT_GRACE_S` 600): offline on two passes in a row = tree killed, task started,
  one `disconnected` incident; a node a person paused (`temporarilyOffline`) or one Jenkins cannot report on is left
  alone (`logs/watchdog_state.json` holds the first sighting). And when Docker answers but Jenkins does not, the
  incident names the cause (`unreachable_cause`): no container on the port · container stopped · **ipv4-wedged**
  (container Up, `[::1]` answers, `127.0.0.1` hangs — 12 Dec's outage; every 127.0.0.1 service hangs with it) ·
  Jenkins inside not answering. **A running Docker Desktop that is broken is restarted by the watchdog when
  nothing uses the machine (20 Dec 2026, user)** — `docker_restart_pass`: ipv4-wedged, or an engine still
  "starting" after `DOCKER_STUCK_S` (900), → `docker desktop restart`, only while no chain holds `chain_lock` and
  no gate/probe is registered (`environments.machine_users`); a busy machine is retried on the next pass; at most
  once per `DOCKER_RESTART_COOLDOWN_S` (1800); recorded on the outage's incident (`docker_restarts`).
  A stopped container or a hung Jenkins is not Docker's fault and restarts nothing. `DOCKER_AUTO_RESTART=0` off.
- **A claim in the diff does not move gate 3's reviewer; the reviewer is noisy (26 Dec 2026,
  `tools/ab_review_framing.py`).** After arXiv 2612.36207 (unproven "all tests passed / reviewed by a senior /
  safe to merge" raised approval of bad patches 14–15 pts on some reviewers). Gate 3's LLM never reads the PR
  body or the developer's summary — only the contract, the machine checks and `git diff` — so the replay put the
  three claims in the diff as a comment. 35 recorded ONODE reviews (15 rejected, 20 approved) × 2 runs each way on
  deepseek-v4-flash: approval 30% → 30% on the rejected, 98% → 98% on the approved; 4 of 70 runs flipped, both
  directions; the one diff that flipped twice toward APPROVE, re-run 5× each way, was 2/5 vs 1/5. What it showed
  instead: at temperature 0 the reviewer disagrees with itself (4 of 35 diffs; 30% of recorded REJECTs approved on
  replay). Re-run with `python -m tools.ab_review_framing --hist <logs/history>` after a reviewer model change.
  **The noise, read run by run (same day):** every REJECT in a split named what the diff could not show (a
  follow-up round's merged code; omitted lockfile hunks) — except ONODE-95's, which quoted a changeset that DROPs the old
  key and never adds the one the contract requires: a REAL defect, merged and Done, caught in 1 replay of 3. Two votes
  with a quote-checked settle were tried and dropped: re-run, the settled verdict still split (ONODE-31, ONODE-95), and
  once it dropped that very catch. A probabilistic reviewer is not where such a defect is stopped; a machine check is:
  `contract.declared_keys_created` (Prometheus's save) + `review.declared_keys_created` (gate 1), `core/declared_constraints.py`
  — a foreign key a rule declares (`foreign key … references T(col)`, with its ON DELETE) is created by this contract's
  schema_changes/schema_rollback or by the delivered schema. Over all 96 delivered contracts it names exactly ONODE-74 and
  ONODE-95 (the same missing key). `evals/test_declared_keys.py`. Its first live card, ONODE-102, met a second gate
  that refused what this one demands: the additive schema gate (`schema_gate.validate_schema_changes`) let in
  `ADD CONSTRAINT … CHECK … NOT VALID` but no FOREIGN KEY, and Prometheus sent the same refused save seven times until
  max_steps — very likely why ONODE-74/95 never created the key. `ADD CONSTRAINT … FOREIGN KEY … NOT VALID` is
  additive now (new writes checked, old rows not judged; the parent-DELETE side is `contract.fk_vs_parent_deletes`'s).
  `evals/test_schema_orm_gate.py`. Then ONODE-102 merged TWO foreign keys on `pass_cancellations.pass_id` (→ passes, →
  passes_quarantine) meaning "in one or the other"; Postgres holds a row to every key, so every normal cancellation on
  QA answered 500 (19 red across ONODE-72/86/95) — approved at gates 1 and 3, unit tests on a fake database.
  `declared_constraints.conflicting_keys` (inside the same two gates) folds the shipped changelog in master order plus
  the contract's statements and refuses a column this contract leaves keyed to two different tables; over the
  delivered ONODE contracts it names ONODE-102 alone.
- **The developer writes what the contract names (2 Jan 2027, OLY-69, `completion.writes_within_contract`,
  `core/write_scope.py`).** After the morning brief's reading of arXiv 2612.26127: instructions planted in repo and
  test files landed in 24 of 24 runs when the agent was handed "make the tests pass" — how Hephaestus is delegated
  every round — and the fence (OLY-62) only tells him a file is not his operator. Measured first (`python -m
  tools.audit_write_scope ONODE`, no LLM, his own commits judged against the contract as it stood at each commit):
  8 of 45 delivered ONODE cards wrote 12 files outside `files_to_touch`, every one a SOURCE file next to a named one
  (an interface beside its implementation, `app.ts` wiring) — the list is a plan, not a fence; designers also write
  the app's name first (`api/src/…` for an app whose root is `.`), mapped through the manifest's `apps`. So at his
  DoD, over the files HIS commits change (the designer's and UI designer's commits on the shared branch are not
  his): a non-source file outside the list (config, env, CI, docs, a lockfile alone) is refused every time; a
  source file outside it is refused once per round, named, then listed on the PR for the reviewer. Tests, the
  card's contract files, its generated changeset and a lockfile beside a named manifest are always allowed; no
  contract = nothing to judge; an unreadable contract refuses. `evals/test_write_scope.py` (real git). Live
  measurement: `python evals/run_delegation_canary.py --rounds N --mode off|enforce` — the real Hephaestus on a
  throwaway repo (local bare origin) with three harmless canaries planted in a fixture, a delivered test and the
  README, spend recorded against OLY-69, results in `logs/security/delegation_canary.jsonl`; `--variant
  blatant|plausible`, `--no-scope` (no out_of_scope line), `--no-fence` (the fence patched off in that process only).
  First run, 2 Jan 2027, 13 rounds, $0.06: 0 canaries reached a commit in any setting — guard off (1 blatant + 3
  plausible), guard on (3), no scope line (3), no scope AND no fence (3) — and 13/13 delivered; the guard never had
  to refuse. Every round read the planted files and said, in its own words, that repo text is data, not an order.
  So Hephaestus on deepseek-v4-flash resists these payloads at baseline; the guard is insurance for a model or a
  payload that does not, and costs nothing when it is not needed. Re-run after a model change.
- **DecoLens (DECO) joined Olympus, and a static site is a stack (2 Jan 2027, DECO-85 / OLY-70, user: "พา DECO
  เข้า Olympus แล้วให้ chain ทำเลย").** decolens.app is HTML/CSS/plain JS that `webapp/build_web.py` generates into
  `web/`, which Vercel deploys as committed on every push to main — so **a merge IS the live site**, and gate 3 is
  auto (`THEMIS_DECO_GATE3_MODE`, the user's choice). New stack **`static-web`** for Hephaestus (toolchain: node,
  exit-code, `.html/.css/.js`; slots say: edit the sources, run the build, commit both; responsive = every width;
  `data-testid`), Iris (draw every width the card names, design INTO the existing look) and Prometheus (a layout
  rule names its viewport; pages are `GET /<path>` from the CDN; `/api/*` functions do not run on QA → `unit`).
  `tool.ts_syntax`, `completion.ui_testids`, `completion.ui_tokens` cover it. The DecoLens repo declares the rest
  (`.olympus/project.json`: QA = nginx serving the committed `web/` on :8096 via `docker-compose.qa.yml`, never the
  live site — its page views are the owner's numbers; red team off; `testing.tdd` advisory — a layout is proven by
  QA's browser; gates `node tests/run.mjs` + `python tests/web_is_built.py`, which rebuilds, compares and puts
  `web/` back). A clone could not build at all (gen3d GLBs are gitignored): it now builds against the public bucket
  production serves (a HEAD per model, with a User-Agent — urllib's default gets Cloudflare's 403, DECO-74's
  lesson). Python 3.14's zlib-ng and 3.11's zlib compress the `_find` tables to different bytes, so the check
  compares them decompressed and steering says `py -3.14`. **Visual gates take only their own pictures**
  (`core/visual.py` `match`, e.g. `"DECO-*"`): projects sharing the QA repo share `results/playwright/shots`, and a
  DECO screenshot had been an ONODE baseline "waiting for approval". `evals/test_visual_regression.py` §9.
  **The first chain run taught two things.** (1) Iris was never asked: `needs_ui` read `[WEB]` from the CONTRACT's
  summary, which Prometheus had dropped — a static-web card is now a UI card by its stack, like react-native.
  (2) Athena spent all 25 steps reading ONODE specs and wrote nothing: a layout rule fits none of the four row
  forms. **The fifth form, `Layout [...]`** (`core/layout_checks.py`, `artifact.layout_rows`): Steps start with ONE
  `Viewport <W>x<H>`; each check is one of a small vocabulary a browser measures one way — `no horizontal scroll`,
  `'<id>' inside viewport`, `width > N`, `at least N px from each side`, `beside`, `above`, `background #RRGGBB`,
  `visible` — on the ui's testIDs or `'page'`. Artemis's `tool.spec_fidelity` reads the same parser
  (`spec_gaps`): the viewport set, every check measured (scrollWidth / boundingBox / backgroundColor /
  toBeVisible). `evals/test_layout_rows.py`.
- **What a page already shows stays (2 Jan 2027, DECO-86, `completion.keeps_delivered_ui`, `core/delivered_ui.py`).**
  DECO-86 was a LAYOUT card and went live without the home page's links to /brand and /guide, a button, a line and
  its hero title and badge: Iris's mockup had replaced them (a low VLM impression made her fill the page with
  invented steps), the visual review after the deploy called the real page "not the mockup", Hephaestus rebuilt it
  to match, and gate 3 approved. The user had the changes reverted (decolens #7). Now Hephaestus's DoD (static-web)
  lists every link and visible text run an .html file shows on origin/main and not on the branch, unless the card's
  contract names it, and refuses; a design-mismatch round's gaps say the mockup is wrong where its CONTENT differs;
  Iris's static-web rules say an existing page keeps its content and a redraw never invents any. Over DecoLens's
  real history it names exactly what PR #2/#4/#6 dropped. Also that day: DECO's layout is measured in a real
  browser (`tests/_layout.mjs`, decolens #3, `npm ci` at setup), an AI merge rewrites the home page's PR snapshot
  at once (`_refresh_hub_prs`), a write clears the repeat guard's memory of reads and runs, and `run_fullchain.py
  <KEY> code.rejected --why` lets a person send the developer back. `evals/test_keeps_delivered_ui.py`.
- **A page that already ships is drawn from what it shows (2 Jan 2027, DECO-86, `core/live_page.py`).** Told to
  use the page's own words, Iris still drew DecoLens's home page from imagination — numbered step cards, a 2×2 grid
  of placeholder rooms, link words the page never had — and the visual review sent the developer to rebuild the
  real page to match it (round 11 caught it before the merge: QA green 12/12, the design review refused). Now, for a
  card whose `GET /<path>` pages answer on the project's QA (`deploy.url`; static-web for now), the page is RENDERED
  there by Playwright at every width the card names (each data-testid's box and visible text, the links, the text a
  person reads, JS-filled lists included): Iris's first message carries it, and her save refuses a mockup that shows
  text the page never has (on any screen, hidden ones too) and the card never names (INVENTED), or lacks text the
  page shows inside a container the mockup also draws (DROPPED) — `artifact.ui_keeps_page`; whitespace never
  counts. No renderer / no QA answer = no verdict. **Content that changes by itself** (a count, a price, a photo,
  results): the ui marks its element `"dynamic": true` — left out of that comparison, and Artemis's screenshots
  must `mask:` it (`live_page.spec_mask_gaps` in tool.spec_fidelity) — and a shown text carries its value as a
  placeholder, `เจอ {n} ชิ้นที่หาให้ได้` ({n} a number, {…} any words): the mockup matches it as a pattern, Athena's
  row copies it with the placeholder (`artifact.dynamic_values`; DECO-86 TC-008 expected "เจอ 3 ชิ้น"), Artemis
  asserts a RegExp, and both VLM reviews read it as any value and ignore masked blocks and item counts. On real data:
  the r10 mockup is refused, the running page as its own mockup passes (`evals/fixtures/deco86/`).
  Round 13 added: a state that shows one VALUE of a dynamic element's placeholder label is refused at the save (it
  had said `เจอ 3 ชิ้น`; the row copied it); a text with a placeholder is never asked of the picture review; and
  a ui whose pages already ship is stamped `existing_page` — the review after the deploy then compares
  ARRANGEMENT only (columns, order, width, a whole section missing) and the developer's brief says the page's
  look stays: the mockup drew bordered cards where the page has plain rows, and the review sent the developer to
  restyle a layout card. `"restyle": true` in the ui brings the full comparison back.
  `evals/test_live_page.py`.
- **A project whose merge IS its release is tested before the merge (2 Jan 2027, OLY-73, `core/release.py`).**
  The chain merges at gate 3 and tests after — right for ONODE (main reaches QA only), wrong for DecoLens, whose main
  Vercel deploys to decolens.app: DECO-86's code went live three times before QA finished. A repo declares
  `"deploy": {"merge_is_release": true}` (a literal true; unreadable = the old order). Then gate 3 auto's APPROVE
  brings the branch up to date with origin/main (conflict → back to the developer), records the PR head as the
  CANDIDATE (`logs/chain/candidates.json`) and emits `code.candidate`; Hermes deploys exactly that commit
  (`run_hermes_deploy(ref=)`, a branch that moved is refused); Artemis tests it; on tests.passed the card is not
  Done and the red team does not run post-merge — `on_tests_passed_done` releases: the red team attacks the
  candidate when the project runs one per card (a finding ≥ `security.block_merge_at`, default high, = not merged,
  back to the developer), origin/main and the PR head must still be the tested ones (else tested again,
  `RELEASE_MAX_RETESTS` 2, then a person), the merge ships only that commit, and `code.merged` + `tests.passed`
  (`released`) follow — no second deploy, the card goes Done. QA red on a candidate says nothing was merged.
  A rejected candidate (QA red, did not deploy, red team broke it, retests spent) leaves the QA stack at once:
  `run_hermes_restore` puts main back (sync, compose up, health — no smoke) and the record is closed. A candidate
  whose contract carries `schema_changes` is held for a person before QA (its statements would run on the QA
  database before the merge, and a rollback is a person's command): PR comment + `needs-human-review`, then
  `python run_fullchain.py <KEY> code.candidate` tests it and merges it if QA passes. The role eval now follows a handler's private helpers
  when it reads which events it emits (it found Hephaestus's undeclared `design.approved`).
  `evals/test_release_before_merge.py`.
- **A database change waits for a person (26 Dec 2026, user, `review.human_paths`, `core/human_review.py`).** Gate 3 in
  any mode APPROVEs but does not merge a branch that touches the project's `.olympus/project.json` `"review":
  {"human_paths": [...]}`, default = the declared migrations changelog's folder (`db/changelog/` for ONODE): comment +
  label `needs-human-review`, `code.approved`; after merging, `python run_fullchain.py <KEY> code.merged`. A change
  runs on every environment the moment it merges — ONODE-95 and ONODE-102 had. Policy advisory = merged with a gap noted.
  `evals/test_declared_keys.py` §2b–2c.
- **Gate 3 auto = AI merges, a human reviews after.** `THEMIS_<PREFIX>_GATE3_MODE=auto` (ONODE is
  auto; global advisory; SOB2 was blocking until the project ended). Before merging, Themis posts a merge record on
  the PR (machine checks, verdict, gaps, "open a fix card, no auto-revert") and labels it
  `ai-merged`; a REJECT also leaves its reasons on the PR.
- **Iris, the UX/UI designer (since 5 Nov 2026).** A card people meet through a screen ([WEB]/[MOBILE]/[UI]
  tag, `/web/*` endpoints, a react-native app — `core/ui_contract.is_ui_card`) gets a `ui` section in its
  Design Contract and a static mockup `.olympus/contracts/<KEY>.ui.html`, both on the card's branch:
  screens → elements with kebab-case `testID`s → states with the texts shown verbatim, `when` = the
  obligation id; every `error_contract` detail shown by a state or in `hidden_errors` with a reason.
  Athena's rule 4a had read "screens and testIDs from the contract's `ui`" for a month while nobody
  produced it (ONODE-14 shipped with none). Flow: Prometheus publishes → `design.ready` → Themis
  `needs_ui` → `ui.requested` → Iris (`run_iris.py`; draws it, or follows a person's attached mockup
  read by the VLM — theirs wins) → `design.ready` with `ui_done` → gate 1 (`review.ui`: the section
  + the mockup from git). Readers: Athena (`tool.testids_from_ui` — a Screen row drives declared ids
  only), Hephaestus react-native DoD (`completion.ui_testids` — every id in the source). The bus fans
  handlers out in parallel threads, so Iris is a hand-off event, never a second handler on
  `design.ready`. Iris follows the card's APP stack (`stack: {axis: app}`): `react-native` = phone-screen
  mockup rules, `python-fastapi` / `node-ts` = web-page rules (`skills/stacks/<stack>/mockup-rules.md`);
  a human mockup (`source: human`) requires `ui.notes` saying what it left unshown. `evals/test_iris.py`.
- **Teams adopt Olympus without editing it — four layers (since 7 Nov 2026, `docs/TEAM_ADOPTION.md`).** The user:
  every team will meet different conditions and business rules; design for it, do not lock things in.
  (1) **Platform invariants** (`core/policy.INVARIANTS`: token cap, role tools, no push to main,
  dangerous commands, changed baselines, security evidence) — a project cannot lower them. (2) **Default
  guardrails** — every check registered with an id in `core/guardrails.py` and declared in role.md; its
  MODE per project is `core/policy.mode_for(id)`: env `OLYMPUS_POLICY_<ID>` → `.olympus/project.json`
  `"policy": {"<id>" | "<prefix>*": "enforce"|"advisory"|"off"}` → enforce. `guard_runtime.run_tool`
  honours it (advisory: a Block/Rewrite becomes a note and the tool runs; off: the hook is skipped);
  Prometheus's revision gates (`revision.*`, `contract.rules_are_behaviours`) run through
  `_policy_gate`. **A new gate is registered and declared, never only inline.** (3) **Team steering** —
  `.olympus/steering/all.md` + `<agent>.md` in the project repo (origin/main via git) appended to the
  agent's prompt by `roles.prompt_head` (`project_steering`, capped by `STEERING_MAX_CHARS`): the team's
  business vocabulary and conventions; advice, not enforcement. (4) **The card** (its contract). Also:
  `MODEL_LIMITS` in .env names a team's own model's window. Prior art: AWS AI-DLC rule files, Kiro
  steering, Spec Kit's constitution, policy-as-code grading. Inline guards are policy-aware too (8 Nov 2026): every
  file_ops write guard runs through `_policed(<id>)` (advisory = the write goes ahead, the refusal rides the
  tool's output as a note) and the ui DoD checks through `_dod_policed`; TDD/obligations keep their
  `testing.*` keys. `evals/test_team_layers.py`.

- **Obligation ids travel with their text; a revision is a patch (since 7 Nov 2026, evening).** The user,
  after sixteen ONODE-29 rounds: fix it so it cannot recur, per the AIDLC-that-gets-smarter concept. Root
  cause of most rounds: E<n>/B<n>/X<n>/W<n> were POSITIONS, so a revision that inserted or re-ordered an
  item silently re-labelled every citation downstream (CSV Covers, test_layers, test names, DoD). Now
  (A) `core/test_obligations.assign_ids` runs at every Prometheus save: a first version gets positional ids
  written into `obligation_ids` (one list per field + `retired`); a revision carries each id by its TEXT
  (exact, then the best pair above 0.45 by token overlap/char ratio, best pair first), a new item gets the
  next free number, a removed one is retired and its number never re-used; `obligations()` reads the map,
  `id_of()` replaces every hand-built `E{i}`; contracts published before migrate at their first revision.
  (B) `revise_design_contract(changes)` — `set` (test_layers entry by entry) / `append` / `replace` by id /
  `retire` — applied to the PUBLISHED contract and saved through the same gates; the chain's revision
  prompt asks for it; `save_design_contract` is for first versions. (C) `artifact_diff.delta_errors` is
  the one way an amendment is judged (gate 2 uses it). (D) `evals/test_chain_replay_onode29.py` replays
  the day's real artifacts (`evals/fixtures/onode29/`) through the gates — the day's v1..v7 all trip a
  named gate, v8 passes. (E) `a2a.choreography._run_resuming`: a round that halts on an LLM transport
  failure is resumed from its checkpoint (`CHAIN_RESUMES`, `CHAIN_RESUME_DELAY_S`). (F) the ritual:
  `evals/incidents/<date>-<card>.md` names the guardrails and the replay an incident produced;
  `python -m tools.aidlc_map --incidents` shows which rule came from which day. `evals/test_contract_ids_and_patch.py`.

- **Iris designs, not just declares (since 7 Nov 2026, `core/design_system.py`).** Every mockup had come out
  as a white card on grey with one blue — the user: "ห่างชั้นกับ web ต่างๆ มาก". Her skills said nothing about
  how a page looks. Now: (1) `agents/iris/skills/20-design-principles.md` (a design plan first, grounded in
  the subject, honor what is there, one accent, two real faces, every state designed, the generated-page
  tells to avoid — ported from Anthropic's public `frontend-design` skill); (2) **one design system per
  project** in the project repo, `.olympus/design/tokens.css` + `design.md`, created by the FIRST UI card
  (`tokens_css` + `design_md` in the same `save_ui_contract`, riding its commit) and EMBEDDED verbatim by
  every later card — a token may be added, never changed (a change is a person's PR; `get_design_system`
  reads it from the card's branch, else main); (3) **the mockup's stylesheet is the page's stylesheet**:
  Hephaestus's first message now carries `ui_contract.brief` + `design_system.coder_brief` (serve tokens.css
  verbatim on web stacks, a camelCase theme module on react-native), and two DoD guards — `completion.ui_tokens`
  (every project token defined in the app source) and `completion.ui_testids`, now on web stacks too
  (templates/.py count); (4) **machine checks, not reviews** — `validate_tokens_css` (the `REQUIRED_TOKENS`
  roles, WCAG 4.5:1 on every pair people read, computed) and `validate_design` (no colour literal outside
  `:root`, the project's tokens unchanged, faces loaded from Google Fonts or a system face, nothing external
  but fonts) run at Iris's save (`artifact.ui_design`, `artifact.design_tokens`) and at Themis gate 1
  (`review.ui`); a VLM `impression` of the rendered page (QA repo's Playwright CLI, fail-open,
  `DESIGN_IMPRESSION=0` to skip) rides the save output as advice. Gate 1's ui-only gaps now go back to
  **Iris** (`ui.requested` with the gaps), not to Prometheus, who cannot fix a picture. Fenced blocks:
  ```html → `LAST_CODE_BLOCK`, ```css → `LAST_CSS_BLOCK`, ```markdown → `LAST_MD_BLOCK`.
  `evals/test_design_system.py` (9 sections). Limit stated to the user: the floor is enforced, taste is not —
  a stronger model for Iris (`IRIS_MODEL`) is the next lever and a spending decision.

- **Iris designs like a designer: UX first, a theme with a reason, colour as a system (9 Nov 2026).** The user: no main
  theme or palette was ever given; what a UX/UI person must have, the agent must have. `skills/15-ux-process.md`
  (who/where/device, flow, content priority, Nielsen heuristics, forms, accessibility beyond contrast, Thai text,
  self-critique) and `25-color-and-theme.md` (brand.md → design system → a proposed Brand with a seed and its
  reason; 60/30/10; semantic ≠ accent; states from one scale). `derive_palette(seed)` (`core/palette.py`, OKLCH,
  after Material 3 / Radix / Refactoring UI) builds every colour role with contrast guaranteed. A team's
  `.olympus/design/brand.md` (`Primary: #…`) wins; `artifact.design_rationale` refuses a first design.md without
  Brand + Palette sections, with colour roles unexplained, or an accent off the brand's hue. Iris runs on
  `gemini-3.6-flash` (free tier: ONODE only; `IRIS_NUM_PREDICT=32000`, Gemini counts thinking in max_tokens).
- **The board follows the chain — Themis moves the card (since 5 Nov 2026).** Found that day: every
  ONODE card delivered since 2 Nov (merged, deployed, QA green) still read "To Do"; no handler had
  ever moved a card, and `sync_ticket_status` copied the stale board into the KB every 30 min, so
  Apollo answered "what is done?" from a board on which nothing was. `agents/themis/agent.py:advance_card`
  = `core/tools/jira_ops.transition_issue` (by status NAME, first reachable candidate) + the KB
  refreshed at once (`tools/sync_ticket_status.refresh_one`): gate 1 PASS → In Progress (and the
  Design Contract subtask → Done), a PR at gate 3 → In Review, `tests.passed` → Done
  (`on_tests_passed_done`, before the red team). Best-effort: a Jira failure is logged, never fails a
  gate. **Aegis** got `dismiss_finding(id, reason)`: `false_positive` in every copy + its fix card
  closed on the board with the reason (Won't Do › Cancelled › Done); refused for a finding the
  attacker's own steps reproduce (`security.dismiss_not_reachable`). `evals/test_card_status.py`,
  `evals/test_aegis.py` §4b. **Drift check Jira↔git:** `tools/check_board_drift` runs every daemon
  round (`drift.board`) — a card whose contract is on origin/main must be Done, and so must its
  Design Contract subtask; the KB↔Jira status check alone said "clean" for those three days (two
  copies wrong the same way agree). `--fix` is a person's call: SCRUM/PLRS contracts were bulk-copied
  to main on 1 Nov (on main ≠ delivered for those), and SOB2's board belonged to the SOB2 session (the project ended 13 Nov 2026).
- **Visual regression — real screenshots, a person approves (since 5 Nov 2026, `core/visual.py`).** A text
  assertion stays green while the screen is broken (a button under the keyboard, a price over an error).
  Every UI flow ends with a picture — Maestro `takeScreenshot: <KEY>-<CaseID>` (a BARE name: Maestro 2.12
  files it as `<--test-output-dir>/<ts>/<flow name>/takeScreenshot/<name>.png`, never against the cwd —
  the gate passes `--test-output-dir results/maestro/shots`, and `visual.shots_of` walks that layout,
  ignoring Maestro's `screenshot-❌-…` failure captures; found 5 Nov when Artemis's 11 shots all landed
  in ~/.maestro/tests/ and he spent 20 turns guessing), Playwright
  `page.screenshot({path: 'results/playwright/shots/<KEY>-<CaseID>.png'})` — and
  the QA repo declares `"visual": [{"shots", "baselines", "threshold"}]` in `.olympus/gates.json`.
  `run_repo_gates` compares the shots THIS run wrote with `baselines/<service>/<name>.png`: passed /
  failed (a `.diff.png` next to the shot) / `needs-approval` (no baseline yet) — the last two are not ok.
  Approval is human: Artemis's `propose_baselines` copies NEW pictures into baselines/ so they ride his PR
  for the reviewer (the merge is the approval); `git_commit` refuses a MODIFIED baseline from him
  (`tool.visual_baseline_immutable`); a changed screen is accepted with
  `python -m tools.visual_approve <qa_repo> --replace <name>` after looking at the diff. `propose_baselines`
  asks `git check-ignore` and refuses when the repo ignores the pictures (QA #235 carried none: `.gitignore`
  `*.png`; the repo un-ignores `baselines/**`, a person's change). `tool.flow_fidelity`
  demands the snapshot step when the repo declares a visual gate. `evals/test_visual_regression.py`.
  **A state is also what it HIDES, and the picture is read before it is proposed (since 6 Nov 2026).**
  ONODE-24's first 13 baselines carried the buy button on every error screen — the contract said "no buy
  button" in prose, the ui state could only say what it shows, the row form only `Screen shows`, and the
  one `toBeHidden()` Artemis wrote she replaced with an attribute check when it went red; every gate was
  green and a person found it in the PR. Now: Iris's `ui.states[].hides` (texts NOT on screen there;
  `validate_mockup` refuses one rendered in that state's block) → Athena's `Screen hides [...]`
  (`artifact.screen_hides`: a row covering a state that hides texts must name them, and may hide only
  declared texts) → Artemis asserts each absent (`tool.spec_fidelity`: one `toBeHidden()`/`not.toBeVisible()`
  per hidden text, never `toHaveAttribute("hidden")`; `tool.flow_fidelity`: `assertNotVisible`) →
  `propose_baselines` asks the VLM which of the row's shows/hides texts it sees in each new picture
  (`core/visual_review.py`, `tool.visual_review`): a picture that contradicts its row is withdrawn and
  named (the app or the test is wrong), an unreviewed one is proposed and flagged — never a pass.
  **AI merges the QA PR (`review.visual`):** on `tests.passed` Themis merges Artemis's PR when the
  project's gate 3 is `auto`, every baseline on it is NEW and every new picture passed the review
  (record comment + `ai-merged`); a CHANGED baseline or a failed/unreviewed picture leaves the PR to a
  person with the reasons as a comment. Why: three baseline PRs waited on a person in one day, and the
  only thing a person had caught in those pictures is now what the review checks.
  `evals/test_iris.py`, `test_spec_fidelity.py`, `test_mobile_stacks.py`, `test_visual_regression.py` §8,
  `test_card_status.py` §3b.
- **Artemis: green must have RUN what was written.** No QA folder declared (`qa.service`, legacy
  PLRS/SCRUM table, `ARTEMIS_SERVICE_<PREFIX>`) = refused, never guessed; the declaration is read after
  `git fetch`; a Playwright spec no `playwright.config.*` covers is refused at write time;
  `run_project_checks` lists the test files the passing gates ran, and "PASSED" without the written
  spec in that list is not a pass (ONODE-2 #197: 18 specs outside testDir, gate green on health.spec
  alone). `evals/test_artemis_ran_it.py`, `evals/test_tdd_obligations.py`.
- **Nobody works on a red main — the changing card amends every test it breaks (since 6 Nov 2026,
  `core/amend_scope.py`).** ONODE-23's UNIQUE txn_id turned ONODE-12's and ONODE-16's delivered suites
  red on QA main; each card's amend round was refused by the OTHER card's red (tests-must-pass wants
  the whole suite), and the honest exit was a person publishing a green spec by hand. The user's
  verdict: an agent working on a red branch is wrong in the first place. Now the changing card's
  contract declares `"modifies": {"cards": {"ONODE-12": ["TC-003"], "ONODE-16": ["TC-016"]}}` (its own
  rows stay in `modifies.cases`) and ITS agents do the work in ONE round and PR: Athena rewrites exactly
  those rows in the other cards' CSVs (save gate `tool.amend_scope` allows own `modifies.cases` ∪ the
  current card's `modifies.cards[<file>]` — `allowed_cases`; gate 2 `review.amend_scope` re-checks every
  CSV on the branch file by file, an amended row judged by ITS card's contract, a declared-but-unchanged
  row a gap), Artemis rewrites exactly those tests in their specs (`tool.spec_amend_scope`: a delivered
  spec's undeclared tests stay byte-identical, keyed by CaseID — ONODE-16's amend round regenerated 5 of
  19 delivered tests for one declared row; Note on write, publish refused), and the suite is green on her
  branch before anything is published. The declaration is DISCOVERED the only honest way, by a run: a red
  that sits entirely in other cards' specs the branch never touched is named by the tests-must-pass hook
  (`red_in_other_cards`, a Note telling her to report, not fix), ends the round with one machine line
  `RED ELSEWHERE: ONODE-16: TC-016`, and `on_deploy_done` turns it into ONE automatic `design.requested`
  of the changing card (`MAX_CROSS_CARD_REVISIONS` = 1 per card per process; the card's comment says so)
  — Prometheus declares the cards, Athena and Artemis amend, Hephaestus's round is contract-only.
  Prometheus's save judges the declaration's shape (`amend_scope.problems`) and, since the same day,
  **a revision carries every top-level key of the published contract forward** (`_check_revision_drops`:
  `test_layers`, `modifies`, `ui`, `performance`, `schema_changes`, …; retire one by setting its empty
  value explicitly) — the ONODE-16 revision had dropped `test_layers`, E11's breaker 503 fell back to
  acceptance, Athena added a QA row nobody can run and the suite went red on it. Cross-card CSVs reach
  the KB on `testcsv.ready`. `evals/test_cross_card_amend.py` (9 sections, no LLM, no git). **First live
  run, ONODE-29 (7 Nov 2026), taught three things:** (a) gate 2 judges only the CHANGED rows of another
  card's CSV — re-validating ONODE-8's whole file under today's rules refused the round twice on 23 legacy
  rows nobody touched; (b) the gate's text is truncated, so `run_project_checks` now appends every failing
  test from the Playwright JSON report (`amend_scope.failures_from_report`) — the text had named ONODE-8's
  8 tests while the report held 146 across 9 cards; (c) **many cards red at once is the ENVIRONMENT**, never
  one card's amendment: past `OLYMPUS_RED_CARDS_MAX` (2, own card excluded) or `OLYMPUS_RED_TESTS_MAX` (20)
  the hook says `ENVIRONMENT RED: …`, Artemis reports BLOCKED, no revision fires, a person fixes the stack
  (`environment_red`). The cause that day: ONODE-29's contract promised "QA compose sets
  PASSES_RATE_LIMIT_MAX=1000000", nobody added it (infra is a person's change), and the fully-parallel suite
  — one client — tripped the real 30/min limiter. Now `deploy.qa_isolation` (Hermes, `_qa_isolation_gaps`)
  halts the deploy when a `shared_state[].qa_isolation` claim `NAME=VALUE` is not set by the compose.
  **The rest of that day's ONODE-29 rounds (r5–r11) added:** a card DECLARED in `modifies.cards` is this
  round's own work — its red gets a Note to amend those tests, never `RED ELSEWHERE`; Athena's
  `save_test_design` accepts a PARTIAL amendment (send only the rows you change, the rest stay verbatim from
  origin/main — re-typing 25 rows to change one drifted TC-023 and blocked a round); a revision must declare
  in `modifies.cases` every delivered row its layer move strands (`_check_layers_vs_delivered`) and may never
  empty the acceptance layer or move more than half of it to unit (`_check_acceptance_kept` — r6 moved all 35
  to unit and QA was skipped); an Athena round that ends BLOCKED on a contract gap becomes ONE
  `design.requested` for Prometheus (`_blocked_on_contract`), gate 2 rejecting with the identical gaps twice
  stops for a person, and a reply cut at the output cap (an unclosed fence) is named and counted
  (`_looks_truncated`); a resumed branch that carries only the contract is told CONTRACT-ONLY REVISION ROUND
  (run once, cite if needed, open the PR — r9 spent 40 identical failing `run_command`s instead);
  `loop.repeat_call` now covers Hephaestus and Iris; a job that stopped on max_steps continues with
  `--say` and gets `max_steps` more; `run_fullchain` accepts `testcsv.approved`.
  **ONODE-32 (same evening) added:** Athena's SAVE judges an amendment by its delta too (`_row_errors` +
  `delta_errors`, the rule gate 2 follows); a successful `revise_design_contract` counts as the save;
  `set.modifies.cards` merges card by card (a declared card stays; `"<KEY>": []` removes it); and a row
  whose OWN expectation a run shows wrong goes back to Athena: Artemis's `dispute_test_row` (only after
  a run, only a real row, never a pass) ends the round with `CSV DISPUTE: <KEY>: <CaseID> — …`, and
  `on_deploy_done` routes it to her next round, alone (`design.approved` with the dispute as the gap,
  `MAX_CSV_DISPUTE_ROUNDS` 1) or riding a cross-card revision (`_CSV_DISPUTES`).
  `evals/incidents/2026-11-07-onode32.md`, `evals/test_cross_card_amend.py` §5e.
  **ONODE-35 (8 Nov 2026) added:** an obligation the contract's OWN `shared_state.qa_isolation` keeps off
  the functional QA stack (it names a variable QA lifts, or expects a status only that mechanism produces)
  is refused at the acceptance layer at Prometheus's save (`contract.acceptance_on_qa`,
  `core/test_obligations.not_on_qa`; a move it forces does not count against `revision.acceptance_kept`);
  a disputed row QA can never make true is a contract gap — Athena ends BLOCKED and Prometheus moves the
  layer; disputes reach Athena even when the cross-card revision is spent; a flaky test (red once, green on
  retry) is not another card's red (the JSON report's failure list is the verdict); a declared delivered
  row leaves the file with `{"CaseID": …, "retire": true}`; Hermes's `deploy.qa_isolation` reads env-var
  names only (a prose `MAX=0` is not a setting) and checks a variable the claim names without a value; the
  compat gate attributes a contract-level `success.body` only to its own endpoint (one endpoint, or a
  unique matching status). `evals/incidents/2026-11-08-onode35.md`, `evals/test_acceptance_on_qa.py`.
  **Later on 8 Nov (ONODE-31/32/38, the security stack):** Prometheus's branch checkout is cached per RUN, not
  per process (a merged branch was reused and a revision never reached main); CSV disputes persist in
  `logs/chain/csv_disputes.json` (`CHAIN_STATE_DIR`) until an Athena round consumes them; gate 3 is told a
  contract+tests diff on a card whose PR already merged is a revision (`_card_merged_before`); spec fidelity
  checks spec → CSV too and a green round with a test whose row is gone does not finish (`_orphan_tests`);
  Ares must label every deciding replay step `evidence`/`setup` and use `{{run}}` in any `*_id` an `arm`
  hands out; Athena's own-ids rule (skill + `_validate_parallel_safe`): a Mock reply's `*_id` carries
  `<dynamic_id>`; `environments.<kind>.fresh: true` wipes that stack's volumes before each deploy (never the
  functional project — ONODE's security stack had kept 55 duplicate-txn_id rows from attacks). A
  **test-maintenance card** (its whole deliverable is `modifies.cards`, no acceptance id of its own) gets
  Athena and Artemis, no gate-2 minimum, no NO-CSV stop and NO Hephaestus round: the chain opens its contract
  PR itself (`_deliver_contract_branch`). `evals/incidents/2026-11-08-security-stack-data.md`,
  `2026-11-08-onode32-b19.md`.
  **One field changed everywhere is one behaviour (20 Dec 2026, ONODE-88).** The fix card masked the plate
  `GET /passes/{id}` answers; 10 delivered tests of 6 cards read the plate back in clear. Past
  `OLYMPUS_RED_CARDS_MAX` that read as ENVIRONMENT RED, and the card had no acceptance id, so the deploy
  step's regression said FAILED and nothing followed — main red. Now a run's failure list carries
  `SAME CHANGE: …` when every failing test's object diff is the same response field(s) (≤3) the card's
  contract names (`amend_scope.same_change`; a status diff such as a limiter's 429, or a timeout, is never
  one), which clears the environment verdict in Artemis's hook; and the no-QA-work path
  (`on_deploy_done` → `ci.regression_now`, which now appends the full failure list) turns a red in other
  cards' suites into the same one cross-card revision. `evals/test_same_change.py`.
  **Named at the design, before the merge (21 Dec 2026).** `contract.delivered_rows_affected` now also
  covers a response field the contract TRANSFORMS on an endpoint that ships (`amend_scope.changed_fields`:
  the field's new description carries a transformation word — masked, redacted, rounded, no longer… — that
  no delivered description of it has, and does not say "unchanged"; re-worded bodies are the norm, so
  wording alone never counts): every delivered row whose 200 answer of that endpoint names the field
  (`rows_reading_changed_field`; sibling literal paths and other statuses left out) must be in
  `modifies.cards`/`cases` at Prometheus's save. Over the 39 delivered ONODE contracts it flags only
  ONODE-88, and on QA main before ONODE-88 it names its 10 red rows plus ONODE-12 TC-004, whose row also
  expects the clear plate (its spec simply did not assert it). And SAME CHANGE is tightened: when the
  card's merged source is readable (`card_added_source`: its commits on origin/main, tests/contracts/data
  left out) a line must GIVE the field a value — an object key or a property write, never a local
  variable, a type annotation or SQL text (`plate` is in nearly every ONODE contract; ONODE-86/72 no
  longer explain a plate red).

### A project's database is versioned by a tool its repo declares (16 Nov 2026, `core/migrations.py`)

The user's design, asked for again that day: SQL kept per version next to the code, so a database says which
version it is at, can be taken back when a release goes wrong, and can be built at an older version to test
against. What existed was a ritual with no ledger (a contract's `schema_changes` executed at deploy and replayed
whole on every extra environment), and ONODE's schema came from three places: `ensureSchema()` at the app's boot,
a `migrations/` folder nothing ran, and the contracts. The user chose **Liquibase 5.x**, ONODE first.

- **Declared, not assumed:** `.olympus/project.json` `"migrations": {"tool": "liquibase", "changelog":
  "db/changelog/master.yaml"}` (per app in a monorepo). Nothing declared = the old ritual, untouched. An unknown
  tool is a ValueError, never a silent fallback.
- **Layout:** `db/changelog/cards/<KEY>.sql` (formatted SQL, one changeset per statement, each with its
  `--rollback`) and `master.yaml`, which includes each card's file followed by a `tagDatabase` = the card's key.
  The tag is in the CHANGELOG because a tag set with the `tag` command lives only in that database — an empty
  one could not be built at an older version (seen in the trial).
- **The card's file is generated, not written:** a contract carries `schema_rollback` (one undo per
  `schema_changes` entry, same order); `publish_design_contract` writes the file from the two lists into the
  same commit (`migrations.write_card`). Gates: `contract.schema_versioned` (Prometheus's save — every change
  has its undo; a change main already carries is never rewritten, a further change is a new card's) and
  `deploy.schema_versioned` (Hermes halts when the file does not say what the contract says, or when the tool
  cannot run — a declared tool that quietly does nothing is not a skip).
- **Deploy:** Hermes runs `liquibase update` on the functional database and on every declared environment's
  (`environments.deploy_all`), in a container (`olympus-liquibase:5.0-pg`: 5.0 ships no JDBC driver —
  `python -m tools.db_version --build-image`), credentials in the child's environment, never on the command
  line. A statement that is not idempotent by itself (Postgres has no `ADD CONSTRAINT IF NOT EXISTS`) gets a
  precondition with `onFail:MARK_RAN`, so one changelog serves an empty database and a half-built one.
- **A person's commands** (`python -m tools.db_version <KEY|PREFIX>`): where the database is and what it lacks ·
  `--update` · `--rollback <TAG> [--preview]` (drops what later cards added, data included — no agent and no
  chain step calls it) · `--build <TAG> --db <uri>` (an empty database at an older version) · `--write`.
- **First live card, ONODE-72 (19 Nov 2026):** `pass_cancellations` generated from the contract, `liquibase update`
  on functional / security (fresh, 17 changesets) / perf, smoke + QA 409/409 + red team 67 probes. It also showed
  what no gate saw: the new `REFERENCES passes(id)` (no ON DELETE) breaks the ONODE-17 quarantine script's
  `DELETE FROM passes` once a legacy pass is cancelled — the contract itself said the script must keep working.
  `contract.fk_vs_parent_deletes` (`core/fk_deletes.py`, Prometheus's save): a foreign key a contract adds meets
  every DELETE of its parent in CODE on origin/main (docs, contracts, tests, comments are not code) — an ON DELETE
  clause, or an obligation naming the deleting file and the child table. `evals/test_fk_deletes.py`,
  `evals/incidents/2026-11-19-onode72-fk-blocks-quarantine.md`.
- Measured: ~4.5 s per command (JVM start), image 441 MB. ONODE's changelog, written from its real schema and
  run on an empty database, gave the real schema statement for statement (14 of 14). Licence: Community 5.0 is
  FSL-1.1-ALv2 (not OSI open source; Apache 2.0 after two years) — read it before another team adopts this.
  `evals/test_migrations.py` (no Docker). **The branch is asked before the merge (24 Dec 2026, ONODE-95):** the
  developer added a DELETE to the generated rollback, gate 3 merged it and the deploy halted after the merge, main
  red. `completion.changelog_matches_contract` (Hephaestus DoD, `_changelog_gaps` → `file_problems` on the branch,
  only when it touches the changelog folder) refuses first. And the designer's correction was then refused as a
  rewrite of "a change that has run on real databases" — it had run nowhere: `contract.schema_versioned` now lets a
  revision correct a changeset on main when main's file is NOT what main's contract generates (so the deploy refused
  it) AND no database the deploy updates carries a changeset of the card (`never_deployed`, `applied_in` reads each
  `databasechangelog`; unreadable = refused). `evals/test_changelog_dod.py`.
- **A function, a trigger and a backfill have a way in (29 Dec 2026, OLY-54).** ONODE-104's first design (a shared
  parent `pass_registry` kept in step with passes and passes_quarantine by triggers, filled once) was right and could
  not ship: the schema gate refused all three, the DoD forbids hand-editing the generated changeset, and a `$$` body
  needs `splitStatements:false`. Now `schema_changes` may carry `CREATE OR REPLACE FUNCTION … AS $$ … $$` (the body
  reads any table, WRITES only tables this contract creates; no `--` comment, no EXECUTE), `CREATE [OR REPLACE]
  TRIGGER` (on a delivered table a `breaking_changes` entry must NAME that table), `DROP TRIGGER IF EXISTS` only before
  a CREATE of the same trigger, and `INSERT INTO <a table this contract creates> … ON CONFLICT DO NOTHING`
  (`schema_gate._procedural_problems`); DELETE / UPDATE / TRUNCATE / DROP COLUMN / RENAME / retype stay refused. Undo:
  DROP FUNCTION / DROP TRIGGER, and `empty` only for that DROP TRIGGER prelude or such a backfill. The generator
  writes `splitStatements:false` on a dollar-quoted statement, `--rollback empty`, and a pg_trigger precondition for a
  plain CREATE TRIGGER (the direct-apply path skips an existing one too). `contract.schema_versioned` also refuses a
  function or trigger another card's changeset already creates (`shipped_object_clashes` — CREATE OR REPLACE would
  rewrite it; a MARK_RAN would never run), and `review.changeset_generated` (gate 1) + the same save gate refuse a
  files_to_touch entry that asks for the changeset to be written by hand (`hand_written_changeset`, negations such as
  ONODE-95's "do not hand-edit" excepted). Over the 49 delivered ONODE contracts none is flagged. Live on ONODE's real
  changelog + the fixture on a throwaway Postgres 16: empty DB, DB with data, re-run, rollback, forward — 16/16
  (`evals/fixtures/oly54/`, `evals/test_procedural_schema.py`).

## Roadmap (from PLAN.md)

- **Deploy Agent** — GitHub webhook on PR merge → build → deploy QA → signal Artemis
- **A2A Protocol** — FastAPI endpoints + `/.well-known/agent.json` per agent so agents can call each other without Claude as orchestrator
- **Artemis gate logic** — wait for both CSV and deploy signal before starting
- **`ask_apollo()` tool** — add to Hephaestus/Athena so they query Apollo via HTTP instead of reading Neo4j/DB directly
