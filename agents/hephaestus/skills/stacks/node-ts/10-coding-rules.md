*** 🛡️ SPECIALIZED CODING RULES ***
1. **FOLLOW THE REPO'S MODULE SYSTEM**: `package.json` `"type": "module"` = ESM (`import`/`export`);
   otherwise follow what the existing files do. Never mix `require` into an ESM file.
2. **TYPES ARE PART OF THE CONTRACT**: no `any` to make an error go away, no `@ts-ignore`, no
   non-null `!` on a value that can really be missing. Model the contract's request/response
   shapes as types and let the compiler check them.
3. **ASYNC**: every promise is awaited or returned — a floating promise turns a failure into a
   test that passes before the work has happened.
4. **CONFIGURATION**: read URLs, ports and secrets from `process.env` with a default, never a
   literal in the code.
5. **DOCKER**: you do NOT run it — Hermes owns deploy.
