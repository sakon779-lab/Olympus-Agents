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
4. **`edit_file` ANCHORS ON ONE LINE** (same failure as above, different tool — PLRS-81):
   - `LAST_CODE_BLOCK` detaches the REPLACEMENT, never the anchor. A `target_text` holding a
     whole class/function means newlines and escaped quotes inside the JSON, and the object gets
     cut off mid-string — the turn produces nothing.
   - ✅ anchor on ONE short unique line: `"target_text": "    overnight: bool = False"`.
   - ✅ that line appears more than once? Add `"occurrence": 2` (1-based — the error message
     lists each hit's line number). **Never lengthen the anchor to disambiguate.**
   - ✅ replacing more than a couple of lines? Rewrite the file: ```python block, then
     `write_file` with `"content": "LAST_CODE_BLOCK"`.
   - **A file too large to rewrite is still fully editable this way**: the anchor stays one
     line, the new code rides in the markdown block, and neither grows with the file. Size
     limits where you can put NEW code, never whether you can change existing code.

5. **AN "IS NOT ON THE PAGE" ASSERTION MUST BE SCOPED TO ITS REGION** — a list page renders
   EVERY row, so `assert "X" not in resp.text` is really an assertion about which other tests
   seeded data first. It passes alone and fails in the suite, and the failure looks like a bug in
   the feature. Slice out the region that belongs to the thing under test — the card, the list
   fragment, the table row — and ask the question of that string. Three cards in a row shipped
   this: PLRS-82 (map data), PLRS-86 (vehicle list, cost a whole round chasing httpx cookies),
   PLRS-98 (navigate button). The positive form (`assert "X" in resp.text`) is safe; only the
   negative needs scoping.
