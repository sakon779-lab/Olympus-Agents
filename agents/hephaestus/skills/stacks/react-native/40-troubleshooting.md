*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. READ THE FIRST ERROR**: Jest prints the failing assertion (`Expected` / `Received`) and the
   source line; a render error names the component. Fix that exact line — do not change logic at random.
**2. "Unable to find an element with testID"**: the id is missing, misspelled, or the element is
   not rendered yet (use `findBy…` for anything that appears after an `await`). Read the component
   before changing the test.
**3. TRANSFORM / "Cannot use import statement outside a module"**: the package needs to be in the
   preset's `transformIgnorePatterns` exception list — follow how the repo's jest config already
   handles it; do not hand-roll a babel config.
**4. "act(...)" WARNINGS**: a state update happened after the test stopped waiting — await the
   result with `findBy…`/`waitFor`, never silence the warning.
**5. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**6. SYSTEM INTERVENTION = READ THE DISTILLED ERROR**: after repeated failures the system injects
   the runner's actual error lines. Trust them; fix the root cause in the right file. NEVER weaken,
   skip (`it.skip`, `.only`) or delete an assertion to force a green run.
**7. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
