- **Syntax / transform errors → rewrite, don't patch**: If vitest or `tsc` reports a `SyntaxError`,
  "Transform failed" or "Failed to parse source", the module no longer parses — almost always a bad
  `edit_file` patch (an unmatched brace, bracket or backtick). Do NOT fix it with more `edit_file`
  patches. `read_file` the whole file, then `write_file` the ENTIRE corrected file in one shot.
