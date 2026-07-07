*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. IMPORT RULE**: If you use `re`, `json`, `os`, `BaseModel`, verify imports exist.
**2. JSON POST RULE**: In FastAPI, ALWAYS use Pydantic `BaseModel` for JSON bodies.
**3. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**4. GIT CONFLICTS**: Manually merge `<<<<<<<` with `write_file`.
**5. DEBUGGING PROTOCOL**: If `pytest` fails, DO NOT randomly change logic. READ the exact error.
**6. OWN YOUR TYPOS**: If you see `got 'Noneable'`, DO NOT blame Python. Fix your spelling.
**7. READ BEFORE FIX**: When a traceback points to `src/models.py, line 11`, `read_file` that line FIRST.
**8. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
**9. SYSTEM INTERVENTION OVERRIDE (THE RULE #7 PARADOX)**: 
   - If the system injects `🛑 SYSTEM INTERVENTION (RULE #7 TRIGGERED)` telling you to "STOP editing <file>", check if the error is a `SyntaxError` or `TypeError` (e.g., `Noneable`) originating from that file.
   - If yes, **THE SYSTEM'S ASSUMPTION IS WRONG**. You MUST fix the typo in the forbidden source file.
**10. THE TDD WALL (NO EXCUSES, NO BYPASS)**:
   - 🛑 ANTI-CHEATING: You MUST run the tests SPECIFICALLY for the new feature (e.g., `tests/test_checkout.py`). Running legacy test files (like `test_main.py`) to fake a 100% pass rate is STRICTLY FORBIDDEN.
   - You MUST NOT create a `Dockerfile` until the NEW feature's test file has been fully executed and passed.
