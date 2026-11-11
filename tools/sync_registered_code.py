# -*- coding: utf-8 -*-
"""Recent code of every registered project → the KB, whoever merged it.

The code.merged autosync only fires for merges the chain makes. SOB2's merges belong to its own
session, so its code had never reached the graph (found by tools/check_kb_coverage, 3 Nov 2026) —
and any merge a person makes by hand is the same blind spot. The daemon runs this every round:
for each project registered with DEV_REPO_URL_<PREFIX>, refresh Apollo's OWN clone to
origin/main and ingest what changed in the last N hours.

The legacy pilots (PLRS, SCRUM) are skipped: their CodeNodes are keyed on a clone an agent
works in, and refreshing that clone from a daemon is how a developer's branch gets yanked away
mid-round. The chain's autosync still covers them.

    python -m tools.sync_registered_code [HOURS]        # default 2

exit code: 0 = every project synced (or had nothing new) · 1 = at least one failed
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"


def main() -> int:
    hours = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    from a2a.choreography import _CODESYNC_LEGACY, _codesync_target, _refresh_clone
    from core.contract_store import project_prefixes
    from tools.sync_code_pipeline import run_recent_code_sync
    failed = 0
    for prefix in project_prefixes():
        if not prefix or prefix in _CODESYNC_LEGACY:
            continue
        target = _codesync_target(f"{prefix}-1")
        if not target:
            continue
        repo, _epic = target
        try:
            _refresh_clone(repo, f"{prefix}-1")
            # bind to a ticket the graph has: the project's newest published design
            from core.tools.neo4j_ops import get_neo4j_driver
            d = get_neo4j_driver()
            try:
                with d.session() as s:
                    rec = s.run("MATCH (t:Ticket) WHERE t.id STARTS WITH $p AND t.id ENDS WITH '-DESIGN' "
                                "RETURN replace(t.id, '-DESIGN', '') AS k ORDER BY size(t.id) DESC, t.id DESC "
                                "LIMIT 1", p=f"{prefix}-").single()
            finally:
                d.close()
            # a project whose cards never go through the chain (Olympus itself, OLY) has no design
            # to bind to: CODESYNC_EPIC_<PREFIX> names its epic (11 Nov 2026)
            from core.config import env_value
            epic = env_value(f"CODESYNC_EPIC_{prefix}") or (rec["k"] if rec else None)
            if not epic:
                print(f"{prefix}: no published design yet and no CODESYNC_EPIC_{prefix} — nothing to bind code to, skipped")
                continue
            out = str(run_recent_code_sync(repo_path=repo, hours=hours, epic_key=epic))
            print(f"{prefix}: {out.strip().splitlines()[-1][:200] if out.strip() else 'done'}")
        except Exception as e:  # noqa: BLE001 — one project failing must not hide the others
            failed += 1
            print(f"{prefix}: ❌ {str(e).splitlines()[0][:200]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
