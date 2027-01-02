*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**:
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Retrieve the published Design Contract (`ask_apollo`) — it IS the spec (the pages, the widths,
     the `data-testid`s QA will drive, texts verbatim). Do NOT write a separate spec file.
2. **PHASE 2: EXPLORE**: `read_file` the README and the repo's steering, then the source of the page
   your card changes and its existing tests. Learn whether the deployed folder is GENERATED and by
   which command — that decides which files you edit.
3. **PHASE 3: TDD CYCLE**:
   - Write a failing test next to the existing ones. Run ONLY that file (Expect Fail).
   - Change the source. Run the repo's build if it has one, then the same test (Expect Pass).
   - 🛑 **CRITICAL GATE**: If the build or the tests fail, YOU MUST STAY IN THIS PHASE.
4. **PHASE 4: (NOT YOURS — DO NOT SERVE OR DEPLOY)**: no static server, no `vercel`, no container.
   Hermes serves the built site for QA.
5. **PHASE 5: DELIVERY**:
   - Final check: run the build once more and the repo's whole test command — the generated folder
     must be exactly what the sources build (commit it), and nothing else may turn red.
   - `git_commit` -> `git_push` -> `create_pr` -> `task_complete`.
