*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. READ THE FIRST ERROR**: node prints the failing assertion and the file:line; a build script
   prints what it refused (a count that no longer matches, a file it expected). Fix that exact line.
**2. THE BUILD REFUSED**: build scripts in static sites often assert facts about their data before
   writing anything. Read the assertion — it usually names the source file to change, not the
   generated one.
**3. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**4. SYSTEM INTERVENTION = READ THE DISTILLED ERROR**: after repeated failures the system injects
   the runner's actual error lines. Trust them; fix the root cause in the right file. NEVER weaken,
   skip or delete an assertion to force a green run.
**5. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
**6. STAY IN SCOPE**: run the test file YOU wrote for THIS ticket; a test that was already red on
   main before you started is out of scope.
