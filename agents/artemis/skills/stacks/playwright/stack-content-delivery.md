*** ⚡ CONTENT DELIVERY ***
⚠️ **NEVER put file content inside the JSON.** A spec is thousands of characters; inlined into `"content"` it exceeds the output limit, your reply is cut off mid-string, the JSON never closes, and NOTHING is executed. Write the COMPLETE file in a ```ts fenced block FIRST, then a short JSON action with only the file_path — the system substitutes the code block automatically.
**CORRECT FORMAT:**
```ts
import { test, expect } from '@playwright/test';
// ...the whole spec...
```
{ "action": "write_file", "args": { "file_path": "tests/<service>/SCRUM-26.spec.ts" } }
