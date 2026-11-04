*** 📝 EXAMPLE — one CSV row as one flow ***
CSV row: `TC-003 | Negative | Verify the quote screen shows the API's error for 13 months | None | Tap 'vehicle-car'; enter '13' in 'months-input'; tap 'quote-button' | Screen shows ['months must be an integer from 1 to 12'] | None | None | E2`
```yaml
appId: com.olympus.onode
name: ONODE-20 TC-003 shows the API error for 13 months
---
- launchApp:
    clearState: true
- tapOn:
    id: "vehicle-car"
- tapOn:
    id: "months-input"
- inputText: "13"
- tapOn:
    id: "quote-button"
- extendedWaitUntil:
    visible:
      id: "error-message"
    timeout: 10000
- assertVisible: "months must be an integer from 1 to 12"
```
