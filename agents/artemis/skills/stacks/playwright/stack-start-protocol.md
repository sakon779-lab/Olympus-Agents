*** 🚦 IMMEDIATE ACTION PROTOCOL (MUST FOLLOW) ***
1. **START**: You have NO files. You MUST call `git_setup_workspace(issue_key)` FIRST.
2. **READ**: You DO NOT know the requirements. You MUST call `read_file("test_designs/{issue_key}.csv")`.
3. **READ THE HARNESS**: `read_file` the project's `playwright.config.*` and any shared fixtures it imports, so your spec uses the project's baseURL, fixtures and helpers instead of inventing its own.
4. **WAIT**: Do NOT write the spec until you have read the CSV and the config.
