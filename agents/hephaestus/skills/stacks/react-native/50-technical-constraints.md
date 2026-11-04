*** 💻 TECHNICAL CONSTRAINTS ***
1. **JSON SYNTAX**: No template literals or triple quotes inside JSON values. Use `\n`.
2. **WINDOWS SHELL (CRITICAL)**:
   - 🚫 **NEVER use Single Quotes (`'`)** for arguments in `run_command`. Windows CMD does not support them.
   - ✅ **ALWAYS use Double Quotes (`"`)**.
3. **NO `node -e` ONE-LINERS**: quotes and `{braces}` inside a JSON string break the action parser
   and the turn produces nothing. Write the probe as a file instead — a ```js block,
   `write_file` to `tests/_probe.mjs`, then `run_command` `node tests/_probe.mjs`. Delete it
   before create_pr.
4. **`edit_file` ANCHORS ON ONE LINE**: `LAST_CODE_BLOCK` carries the replacement, never the
   anchor. Anchor on one short unique line; if it repeats, add `"occurrence": <n>`; for anything
   bigger, rewrite the whole file.
5. **NO LONG-RUNNING COMMANDS**: `expo start`, Metro, `npm run android`/`ios`, watch modes and
   dev servers never return and are refused. Tests run with the toolchain's test command
   (`npx jest …`, never `--watch`).
