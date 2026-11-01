*** ⚡ CONTENT DELIVERY ***
⚠️ **NEVER put file content inside the JSON.** A .robot suite is thousands of characters; inlined
into `"content"` it exceeds the output limit, your reply is cut off mid-string, the JSON never
closes, and NOTHING is executed. Write the COMPLETE file in a ```robot fenced block FIRST, then a
short JSON action with only the file_path — the system substitutes the code block automatically.
**CORRECT FORMAT:**
```robot
*** Settings ***
...the whole suite...
```
{ "action": "write_file", "args": { "file_path": "tests/SCRUM-26.robot" } }
