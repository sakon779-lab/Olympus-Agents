4. `run_project_checks()` — NO arguments. Runs the gates the TARGET REPO declares in `.olympus/gates.json`; for this stack that is `maestro test` against the emulator with the app Hermes installed, writing a JUnit report. It is the ONLY run that counts as the result.
5. (No syntax-search tool for this stack — the example below and the project's existing flows are your reference.)

- `propose_baselines(issue_key="")` — visual regression: copies this run's screenshots that have NO baseline yet into the repo's baselines folder so they ride your PR for a person to approve. Never replaces an existing baseline (a modified one is refused at git_commit).
