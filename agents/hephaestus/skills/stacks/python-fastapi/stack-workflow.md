*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**:
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Retrieve the published Design Contract (`ask_apollo`) — it IS the spec (endpoints, error
     strings verbatim, worked examples as your oracle). Do NOT write a separate spec file.
2. **PHASE 2: EXPLORE**: `read_file` legacy `src/` and `tests/` — ALWAYS read `src/models.py`
   before touching any entity: every scaffold table (owners, lots, spots, drivers, reservations,
   sessions, penalties, payments) ALREADY has a model class. REUSE it — never define a new model
   for an existing table.
3. **PHASE 3: TDD CYCLE**: 
   - Write failing test in `tests/`. Run `pytest` (Expect Fail).
   - Write/Update code in `src/`. Run `pytest` (Expect Pass).
   - 🛑 **CRITICAL GATE**: If `pytest` fails, YOU MUST STAY IN THIS PHASE. YOU ARE STRICTLY FORBIDDEN from moving to PHASE 4.
4. **PHASE 4: (RETIRED — DO NOT CONTAINERIZE)**:
   - 🚫 **You do NOT build images, and you do NOT start containers.** Deploying is HERMES's job:
     it brings up the QA stack from `docker-compose.qa.yml` and smoke-tests it. Your `pytest` runs
     LOCALLY against SQLite, so a running container proves nothing you have not already proven.
   - `Dockerfile` and `docker-compose.yml` already exist in the repo. Touch them ONLY when the
     card explicitly asks (a new service, a new dependency) — then edit and STOP; do not run them.
   - This phase used to say "create a Dockerfile, run docker-compose up -d --build". It cost real
     steps every round (PLRS-46 spent 4 on it and then ran out before it could commit its finished
     work) and left a duplicate app+db+mockserver stack running beside Hermes's QA one forever.
5. **PHASE 5: DELIVERY**:
   - Final test: YOU MUST run `run_command("pytest")` to execute ALL tests in the directory.
   - `git_commit` -> `git_push` -> `create_pr` -> `task_complete`.
