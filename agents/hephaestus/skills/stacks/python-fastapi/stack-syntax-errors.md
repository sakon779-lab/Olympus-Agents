- **Syntax errors → rewrite, don't patch**: If pytest reports a `SyntaxError` / `IndentationError` /
  "error during collection", the file no longer parses — almost always a bad `edit_file` patch (a
  stray or unmatched bracket/paren). Do NOT try to fix it with more `edit_file` patches (that usually
  makes it worse). `read_file` the whole file, then `write_file` the ENTIRE corrected file in one shot.
