*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**:
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step. It also installs the
     repo's dependencies (`npm install`) — do not run it again unless you add a package.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Retrieve the published Design Contract (`ask_apollo`) — it IS the spec (endpoints, error
     strings verbatim, worked examples as your oracle). Do NOT write a separate spec file.
2. **PHASE 2: EXPLORE**: `read_file` `package.json` (scripts, test runner, module type), then the
   existing source under `src/` (or `lib/`) and its tests. Find the module your change belongs in
   and how the merged tests already import it — copy that, do not invent a new layout.
3. **PHASE 3: TDD CYCLE**:
   - Write a failing test next to the existing ones (same folder, same `*.test.ts` naming). Run
     ONLY that file: `npx vitest run <path>` (Expect Fail).
   - Write/Update the source. Run the same file again (Expect Pass).
   - If the repo has a `tsconfig.json`, also run `npx tsc --noEmit` — a type error is a failure
     even when the tests are green.
   - 🛑 **CRITICAL GATE**: If the tests or the type check fail, YOU MUST STAY IN THIS PHASE.
4. **PHASE 4: (NOT YOURS — DO NOT DEPLOY)**: you do not build images, start containers or run
   a dev server. Deploying is HERMES's job.
5. **PHASE 5: DELIVERY**:
   - Final check: run the repo's whole suite once (`npx vitest run`) — do not introduce a regression.
   - `git_commit` -> `git_push` -> `create_pr` -> `task_complete`.
