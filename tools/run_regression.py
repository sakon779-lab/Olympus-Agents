# -*- coding: utf-8 -*-
"""Run a project's regression of record through whatever CI it declares (core/ci).

    python -m tools.run_regression ONODE-8             # jenkins → queue the job · none → run it here
    python -m tools.run_regression ONODE-8 --collect   # github-actions → pull the last run's report

The card key only picks the project (its `.olympus/project.json` "ci"); the whole suite runs.
No LLM is involved anywhere — re-running costs no tokens.

exit code: 0 = started / ran (a red suite is still exit 0: the verdict is in the KB) · 2 = could not
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2
    key = args[0].strip().upper()
    from core.ci import collect, run_regression
    try:
        print(collect(key) if "--collect" in sys.argv else run_regression(key))
    except Exception as e:  # noqa: BLE001 — "could not start" is not a red suite
        print(f"❌ {key}: {str(e)[:400]}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
