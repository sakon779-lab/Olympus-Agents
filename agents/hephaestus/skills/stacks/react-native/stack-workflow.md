*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**:
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step. It also installs the
     app's dependencies — do not run it again unless you add a package.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Retrieve the published Design Contract (`ask_apollo`) — it IS the spec (screens, the API calls
     they make, error strings verbatim, the `testID`s QA will drive). Do NOT write a separate spec.
2. **PHASE 2: EXPLORE**: `read_file` the app's `package.json` (scripts, jest preset), `app.json`,
   then the existing screens and their tests. Find where your screen belongs and how the merged
   tests render and mock — copy that, do not invent a new layout. In a monorepo the app lives in
   its own folder (the contract's `app`); stay inside it.
3. **PHASE 3: TDD CYCLE**:
   - Write a failing test next to the existing ones. Run ONLY that file with the toolchain's test
     command (Expect Fail).
   - Write/Update the screen. Run the same file again (Expect Pass).
   - If the app has a `tsconfig.json`, also run `npx tsc --noEmit` in the app's folder — a type
     error is a failure even when the tests are green.
   - 🛑 **CRITICAL GATE**: If the tests or the type check fail, YOU MUST STAY IN THIS PHASE.
4. **PHASE 4: (NOT YOURS — DO NOT BUILD)**: no Metro, no emulator, no `expo run`, no gradle.
   Building and installing the app is HERMES's job.
5. **PHASE 5: DELIVERY**:
   - Final check: run the app's whole test suite once — do not introduce a regression.
   - `git_commit` -> `git_push` -> `create_pr` -> `task_complete`.
