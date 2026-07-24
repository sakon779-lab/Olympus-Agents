*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. IMPORT RULE**: If you use `re`, `json`, `os`, `BaseModel`, verify imports exist.
**2. JSON POST RULE**: In FastAPI, ALWAYS use Pydantic `BaseModel` for JSON bodies.
**3. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**4. GIT CONFLICTS**: Manually merge `<<<<<<<` with `write_file`.
**5. DEBUGGING PROTOCOL**: If `pytest` fails, DO NOT randomly change logic. READ the exact error.
**6. OWN YOUR TYPOS**: If you see `got 'Noneable'`, DO NOT blame Python. Fix your spelling.
**7. READ BEFORE FIX**: When a traceback points to `src/models.py, line 11`, `read_file` that line FIRST.
**8. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
**9. SYSTEM INTERVENTION = READ THE DISTILLED ERROR**:
   - After repeated pytest failures the system injects `🛑 SYSTEM INTERVENTION` containing the *actual* `E ...`/`ERROR`/`FAILED` lines pytest printed. TRUST those lines — they name the real exception (e.g. `NameError` = missing import; `no such table` = missing `StaticPool`; `AssertionError` = your output ≠ the expected value).
   - Fix the ROOT CAUSE of that specific exception in the correct file. NEVER weaken, loosen, or delete a test assertion to force a green run — the design contract's worked_examples are the oracle.
**10. STAY IN SCOPE — RUN ONLY YOUR TICKET'S TEST FILE (NO EXCUSES, NO BYPASS)**:
   - ✅ Validate your work by running the test file YOU created for THIS ticket, by path: `pytest tests/test_<feature>.py -v` (e.g. `pytest tests/test_loyalty.py`). That file passing green is your completion gate.
   - 🚫 Do NOT run a bare `pytest` and then try to fix RED tests in OTHER feature files (e.g. `test_checkout_validation.py`, `test_password_validation.py`). Those belong to other tickets and were already failing before you started — fixing them is OUT OF SCOPE and wastes your steps. Your only duty toward them is: do not introduce a NEW regression.
   - 🛑 ANTI-CHEATING: running a legacy/unrelated test file to fake a 100% pass rate is STRICTLY FORBIDDEN.
   - You MUST NOT create a `Dockerfile` until YOUR feature's test file has been fully executed and passed.
