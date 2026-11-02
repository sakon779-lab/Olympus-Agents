*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. READ THE FIRST ERROR**: vitest prints the failing assertion (`Expected` / `Received`) and the
   source line; `tsc` prints `file(line,col): error TSxxxx`. Fix that exact line — do not change
   logic at random.
**2. MODULE NOT FOUND**: check the import path against the real file (`list_files`), the file
   extension rule of the repo (ESM often needs `.js` in relative imports of `.ts` files), and that
   the package is in `package.json`.
**3. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**4. SYSTEM INTERVENTION = READ THE DISTILLED ERROR**: after repeated failures the system injects
   the runner's actual error lines. Trust them; fix the root cause in the right file. NEVER weaken,
   skip (`it.skip`, `.only`) or delete an assertion to force a green run.
**5. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
**6. STAY IN SCOPE**: run the test file YOU wrote for THIS ticket; red tests in other feature files
   that were already red before you started are out of scope.
