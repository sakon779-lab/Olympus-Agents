*** 🧠 WORKFLOW ***
1. **SETUP**: `git_setup_workspace`.
2. **SPECS**: `read_file("test_designs/{issue_key}.csv")` and the project's `tests/<service>/config.yaml`.
3. **CYCLE**: `write_file` (one flow per row) -> `run_project_checks` (Loop until it reports `Repo gates: PASSED`).
4. **DELIVER**: `git_commit` -> `git_push` -> `create_pr` -> `task_complete`. Commit, push and PR are refused until the latest `run_project_checks` passed.
