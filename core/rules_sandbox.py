"""Single source of truth for the rules-as-code sandbox guard.

`contract.rules_code` is a pure-compute `expected(payload)` function that Prometheus
AUTHORS and executes at SAVE time (the worked-example oracle), and Themis RE-EXECUTES
at REVIEW time (the design gate). Both must apply the IDENTICAL guard.

History: the two guards were hand-copied and drifted — Prometheus banned specific
dangerous imports (`import os/sys/subprocess/...`, `requests`, `urllib`, `pathlib`) and
so ALLOWED `import math` / `from datetime import datetime` (needed by any time/pricing
rule), while Themis blanket-banned every `"import "`. Result: a pricing contract
Prometheus accepted, Themis rejected forever — the design loop dead-ended (PLRS-5).

Note Themis re-execs the SAME code Prometheus already exec'd at save time, so Themis
being stricter bought zero security, only false rejects. Keep ONE list here; import it
in both. Blanket substring bans like `"os."` are intentionally NOT used — they
false-match innocent names (`pos.`, `cos.`); once `import os` is banned, `os` can't be
referenced anyway.
"""

# Pure computation only: allow re / math / datetime; block dangerous imports, I/O,
# eval/exec, and network/filesystem libraries.
RULES_BANNED = (
    "import os", "import sys", "import subprocess", "import socket", "import shutil",
    "__import__", "open(", "exec(", "eval(", "compile(", "input(", "globals(",
    "requests", "urllib", "pathlib",
)


def first_banned(rules_code: str):
    """Return the first forbidden construct present in rules_code, else None."""
    lowered = (rules_code or "").lower()
    for banned in RULES_BANNED:
        if banned in lowered:
            return banned
    return None
