# -*- coding: utf-8 -*-
"""Replay a recorded security finding — no LLM, no tokens.

    python -m tools.replay_finding SEC-ONODE-8-1     # one finding
    python -m tools.replay_finding ONODE-8           # every open finding of a card
    python -m tools.replay_finding --open            # every open finding

"STILL OPEN" = the steps still show the hole · "CLOSED" = they no longer do (the fix holds).
This is what Aegis runs to confirm a fix and what a nightly security regression runs to keep a
closed hole closed. It changes nothing: replaying only reads the verdict.

exit code: 0 = every replayed finding is closed · 1 = at least one still open · 2 = could not run, or INCONCLUSIVE (some evidence still holds — never a pass)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"


def main() -> int:
    from core import security_probe as sp
    arg = sys.argv[1] if len(sys.argv) > 1 else "--open"
    found = sp.load_findings()
    if arg == "--open":
        picked = [f for f in found if f.get("status") == "open"]
    elif arg.upper().startswith("SEC-"):
        picked = [f for f in found if f.get("id") == arg.upper()]
    else:
        picked = [f for f in found if f.get("issue_key") == arg.upper() and f.get("status") == "open"]
    if not picked:
        print(f"no finding matches '{arg}'")
        return 2
    still_open = unclear = 0
    label = {sp.OPEN: "🔴 STILL OPEN", sp.CLOSED: "🟢 CLOSED", sp.INCONCLUSIVE: "🟡 INCONCLUSIVE"}
    for f in picked:
        try:
            verdict, transcript = sp.replay(f["steps"], sp.Session(f["issue_key"]))
        except Exception as e:  # noqa: BLE001
            print(f"❌ {f['id']}: could not replay — {str(e)[:200]}")
            return 2
        still_open += verdict == sp.OPEN
        unclear += verdict == sp.INCONCLUSIVE
        print(f"{label[verdict]}  {f['id']} [{f['severity']}] {f['title']}")
        print("   " + transcript.replace("\n", "\n   "))
    # INCONCLUSIVE is never a pass: half the evidence still holding is not "fixed"
    return 1 if still_open else (2 if unclear else 0)


if __name__ == "__main__":
    sys.exit(main())
