*** 🐛 DEBUGGING & TROUBLESHOOTING RULES ***
1. **Read the failure, not your memory**: `run_project_checks` returns Maestro's own error — the command that failed and the element it could not find. Fix what it names.
2. **An element id is not found**: read the app's screen source (the contract names the file) to see the real testID. If the contract's testID is missing from the app, that is a finding against the app — report it, do not switch to tapping by text.
