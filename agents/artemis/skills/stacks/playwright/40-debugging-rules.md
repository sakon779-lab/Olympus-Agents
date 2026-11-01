*** 🐛 DEBUGGING & TROUBLESHOOTING RULES ***
1. **Read the failure, not your memory**: `run_project_checks` returns Playwright's own error (the locator, the expected vs received value). Fix what it names.
2. **Unknown page structure**: read the project's templates / components with `read_file`, or — only if a browser-exploration tool is in your tool list — look at the real page to get its roles and labels. Then write it into the spec; the exploration is never the result.
