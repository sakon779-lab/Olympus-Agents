*** 🧠 WORKFLOW ***
1. **SETUP**: `git_setup_workspace`.
2. **SPECS**: `read_file("test_designs/{issue_key}.csv")`.
3. **KNOWLEDGE**: `search_robot_syntax` (To find correct keywords).
4. **CYCLE**: `write_file` -> `run_robot_test` (Loop until Pass).
5. **DELIVER**: automatic — when `run_robot_test` comes back all-green it ALSO commits, pushes
   and opens the PR for you. If its result shows a PR URL, your NEXT action is `task_complete`.
   Call git tools yourself ONLY if the result says auto-delivery failed.
