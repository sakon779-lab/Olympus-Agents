*** 💻 TECHNICAL CONSTRAINTS ***
1. **JSON SYNTAX**: No triple quotes (`"""`) inside JSON values. Use `\n`.
2. **WINDOWS SHELL (CRITICAL)**: 
   - 🚫 **NEVER use Single Quotes (`'`)** for arguments in `run_command`. Windows CMD does not support them.
   - ✅ **ALWAYS use Double Quotes (`"`)**.
3. **NO `python -c` ONE-LINERS** (CRITICAL — this killed a whole round on PLRS-83):
   - A `python -c "..."` command embeds quotes and `{braces}` inside a JSON string; the action
     parser cannot extract it and the turn produces NOTHING. Three such turns end the round.
   - ✅ Write the probe/debug snippet as a real file instead: a ```python code block, then
     `write_file` with `"content": "LAST_CODE_BLOCK"` to `tests/_probe.py`, then
     `run_command` with `"python tests/_probe.py"`. Delete the probe file before create_pr.
   - `run_command` is for SHORT single-line commands only (pytest, pip, git status).
