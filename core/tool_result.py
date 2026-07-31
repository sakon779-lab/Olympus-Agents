"""Single source of truth for "did this tool call succeed?".

Every agent used to carry its own copy of:

    is_success = "✅" in raw_result or "SUCCESS" in raw_result.upper()

which asks the wrong question. A write-guard REJECTION is a teaching message, and the good ones
teach by contrast:

    ❌ REJECTED — `robot --dryrun` FAILS on this file. The file was NOT changed.
      ❌ Should Be Equal ${a} ${b}
      ✅ Should Be Equal    ${a}    ${b}

The ✅ in the *example* made the rejection read as a success. Two things broke:

  * Artemis printed "✅ File Written" for a file it never wrote, so anyone watching the log — human
    or Claude — was told the opposite of the truth (PLRS-22: three `run_robot_test` calls hunting
    for a file the log insisted existed).
  * Hephaestus flushes its remembered code block on a successful write. A misread rejection threw
    away the very content it was being asked to resend, which is how a round turns into eight
    identical guard rejections (PLRS-22 again).

The marker at the START of the string is the verdict; markers further in are illustration.
"""

_FAIL_PREFIXES = ("❌", "⛔", "[ERROR]", "ERROR:", "Error:", "error:")
_OK_PREFIXES = ("✅", "[SUCCESS]", "🎫", "🌱")


def is_success_output(raw) -> bool:
    """True when a tool's output string reports success."""
    text = str(raw).lstrip()
    if text.startswith(_FAIL_PREFIXES):
        return False
    if text.startswith(_OK_PREFIXES):
        return True
    # Prose result with no leading marker: fall back to the old heuristic, but a ❌ anywhere now
    # vetoes it rather than being outvoted by a ✅ that appears later.
    return "❌" not in text and ("✅" in text or "SUCCESS" in text.upper())
