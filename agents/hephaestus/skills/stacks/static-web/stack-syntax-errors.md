- **Syntax errors → rewrite, don't patch**: if node reports a `SyntaxError` or the build cannot
  parse a file, it no longer parses — almost always a bad `edit_file` patch (an unmatched brace,
  bracket, backtick or tag). Do NOT fix it with more `edit_file` patches. `read_file` the whole
  file, then `write_file` the ENTIRE corrected file in one shot.
