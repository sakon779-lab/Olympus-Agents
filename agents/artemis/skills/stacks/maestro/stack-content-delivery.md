*** ⚡ CONTENT DELIVERY ***
⚠️ **NEVER put file content inside the JSON.** Write the COMPLETE flow in a ```yaml fenced block FIRST, then a short JSON action with only the file_path — the system substitutes the code block automatically. One flow per action.
**CORRECT FORMAT:**
```yaml
appId: com.olympus.onode
name: ONODE-20 TC-001 shows the quote for a car
---
- launchApp:
    clearState: true
- tapOn:
    id: "vehicle-car"
```
{ "action": "write_file", "args": { "file_path": "tests/<service>/ONODE-20/TC-001.yaml" } }
