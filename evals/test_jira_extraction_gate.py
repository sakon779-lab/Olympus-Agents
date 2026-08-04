"""No-LLM checks for the Jira sync's save-time content gate.

The failure this locks down: on 2026-08-04 PLRS-98 was reported as "✅ Sync Flow Completed" while
`business_logic` in Postgres held one character. The model had written a sentence about the
instructions before its JSON; the parser could not read past it, returned {}, and every field
became the "-" placeholder. Re-running the identical sync produced 895 characters — so the
knowledge was reachable the whole time, and a card's requirements were silently replaced by a dash.

    python evals/test_jira_extraction_gate.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.sync_jira_pipeline import (  # noqa: E402
    extraction_problems,
    robust_json_parser,
)

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


GOOD = ('{"summary": "Owner coordinates", "business_logic": "The create-lot form must accept '
        'optional latitude and longitude; empty means unchanged behaviour.", '
        '"technical_spec": "POST /lots/{id}/coordinates returns 400 Invalid coordinates.", '
        '"test_scenarios": "Create with valid lat/lng; create with lat 91 -> 400."}')

LONG_TICKET = "x" * 3000
SHORT_TICKET = "Add a button."


print("=== PARSER: JSON wrapped in prose ===")

# The actual shape of the PLRS-98 reply: commentary first, JSON after.
with_preamble = ("One more thing: The instruction says output JSON ONLY. So we must ensure no "
                 "markdown like ```json. We'll output plain JSON.\n" + GOOD)
check("JSON after a preamble is still found",
      robust_json_parser(with_preamble).get("business_logic", "").startswith("The create-lot"))

check("JSON followed by a trailing note is still found",
      robust_json_parser(GOOD + "\n\nHope this helps!").get("technical_spec", "") != "")

check("fenced JSON still parses",
      robust_json_parser("```json\n" + GOOD + "\n```").get("summary") == "Owner coordinates")

check("plain JSON still parses (no regression)",
      robust_json_parser(GOOD).get("summary") == "Owner coordinates")

# A decoy object before the real one must not win — it carries none of the fields we asked for.
decoy = '{"note": "thinking out loud"}\n' + GOOD
check("a decoy object before the real one is skipped",
      robust_json_parser(decoy).get("summary") == "Owner coordinates")

check("unparseable text yields an empty dict",
      robust_json_parser("I cannot do that.") == {})


print("\n=== GATE: what counts as a failed extraction ===")

check("a full extraction on a long ticket is accepted",
      extraction_problems(robust_json_parser(GOOD), LONG_TICKET) == [])

check("an empty dict is rejected",
      extraction_problems({}, LONG_TICKET) != [])

check("the '-' placeholder on a long ticket is rejected",
      extraction_problems({"business_logic": "-", "technical_spec": "-", "test_scenarios": "-"},
                          LONG_TICKET) != [])

check("a one-character business_logic is rejected (the PLRS-98 shape)",
      extraction_problems({"business_logic": "-"}, LONG_TICKET) != [])

# The bar has to scale with the source, or every genuinely terse card fails forever.
check("a terse ticket is NOT failed for having little to extract",
      extraction_problems({"business_logic": "-", "technical_spec": "-", "test_scenarios": "-"},
                          SHORT_TICKET) == [])

check("business_logic present but spec/scenarios empty is accepted",
      extraction_problems({"business_logic": "The lot form accepts optional coordinates and "
                                             "rejects out-of-range values with 400.",
                           "technical_spec": "-", "test_scenarios": "-"}, LONG_TICKET) == [])

check("structured (dict) business_logic counts as content",
      extraction_problems({"business_logic": {"rule": "coordinates are optional on create, and "
                                                      "out-of-range values return 400"}},
                          LONG_TICKET) == [])

check("None business_logic is rejected, not crashed on",
      extraction_problems({"business_logic": None}, LONG_TICKET) != [])


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} CHECK(S) FAILED")
    for f in FAILURES:
        print("   -", f)
    sys.exit(1)
print("ALL JIRA EXTRACTION GATE CHECKS PASSED")
