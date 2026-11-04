*** 🚦 IMMEDIATE ACTION PROTOCOL (MUST FOLLOW) ***
1. **START**: You have NO files. You MUST call `git_setup_workspace(issue_key)` FIRST.
2. **READ**: You DO NOT know the requirements. You MUST call `read_file("test_designs/{issue_key}.csv")`.
3. **READ THE HARNESS**: `read_file` the project's `tests/<service>/config.yaml` (appId, shared flows) and one existing flow if there is any, so your flows launch the right app the same way.
4. **WAIT**: Do NOT write a flow until you have read the CSV and the config.
