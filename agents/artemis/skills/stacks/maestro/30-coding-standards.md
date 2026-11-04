*** 📏 PROJECT CODING STANDARDS ***
- One flow file per CSV row, named `<CaseID>.yaml`, in the card's folder; every CSV row has exactly one flow.
- `appId:` first (from the project's config.yaml), then `name: <CARD KEY> <CaseID> <what it proves>`, then `---` and the commands.
- Elements by `id:` (testIDs from the contract); assertions by the visible text the CSV names, verbatim.
- Keep a flow short and linear: launch, act, assert. Shared steps (e.g. logging in) go in a `runFlow` of the project's shared folder, never copied between flows.
