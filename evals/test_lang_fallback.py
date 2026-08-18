"""No-LLM checks for SCRUM-46: zero-result Thai questions retry with a translation.

The failure this guards: a Thai conceptual question against English comments returned
"No relevant code chunk found" — which reads as "the graph doesn't know", when the truth
was "you asked in the wrong language". The fallback pays only on the already-failed path.
The translation itself needs an LLM, so this file pins the DECISION logic; the live
end-to-end run happens once at review time, not in CI.

    python evals/test_lang_fallback.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"

from agents.apollo.agent import _should_retry_with_translation  # noqa: E402
from core.tools.neo4j_ops import NO_CODE_RESULTS  # noqa: E402

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


print("== retry decision ==")
check("zero results + Thai question → retry",
      _should_retry_with_translation(NO_CODE_RESULTS, "ทำไมชักโครกถึงถูกกันออกจากคลัง"))
check("zero results + English question → no retry (translation would change nothing)",
      not _should_retry_with_translation(NO_CODE_RESULTS, "why is sanitary ware excluded"))
check("results found + Thai question → no retry (happy path untouched)",
      not _should_retry_with_translation("🛠️ Code: is_twin ...", "ทำไมชักโครกถึงถูกกัน"))
check("mixed Thai question with identifier still retries on zero",
      _should_retry_with_translation(NO_CODE_RESULTS, "ทำไม RIDER_AREA ต้องมี"))
check("empty result text → no retry", not _should_retry_with_translation("", "ทำไม"))
check("empty question → no retry", not _should_retry_with_translation(NO_CODE_RESULTS, ""))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
