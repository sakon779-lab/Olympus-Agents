# -*- coding: utf-8 -*-
"""Published advisories against what our projects ship — the vulnerability KB's round (OLY-48).

    python -m tools.vuln_watch                 # one round: delta from OSV + KEV, new / gone exposures
    python -m tools.vuln_watch --full          # forget the cursors and ask about every dependency again
    python -m tools.vuln_watch --show [REPO]   # what the KB holds now, no network
    python -m tools.vuln_watch --no-cards      # a round that opens no fix card
    python -m core.vuln_results [P|KEY]        # the kept results: rounds + red-team proofs

A NEW hole in what a project ships opens ONE fix card per package version for the projects in
VULN_CARD_PROJECTS, and starts its chain where the project's security.auto_fix admits the
severity (core/vuln_kb.fix_cards); every other project is reported only.

No LLM. The daemon runs it every KB-sync round; a quiet round reads a few KB of OSV's
change list and asks nothing else (core/vuln_kb.py says how).

exit code: 0 = round done, nothing new · 3 = new exposures (the round's report names them) ·
1 = the round could not read the world or our repos (an error is never "nothing new")
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core import vuln_kb as vk  # noqa: E402

CLEAN_PHRASE = "no new exposures"


def show(repo: str = "") -> int:
    st = vk._load()
    exp = [e for e in (st.get("exposures") or {}).values() if not repo or e["repo"].upper() == repo.upper()]
    last = st.get("last_round") or {}
    print(f"vulnerability KB — last round {last.get('at', 'never')}, {last.get('deps', 0)} dependencies, "
          f"KEV {((st.get('kev') or {}).get('version')) or '—'}")
    if not exp:
        print("  no exposures")
        return 0
    by = {}
    for e in exp:
        by.setdefault(e["repo"], []).append(e)
    for r, es in sorted(by.items()):
        runtime = [e for e in es if not e.get("dev")]
        print(f"\n{r}: {len(es)} exposure(s) — {len(runtime)} in what ships, {len(es) - len(runtime)} dev-only")
        for e in vk.order(es):
            print("  " + vk.line(e))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--show", nargs="?", const="", default=None)
    ap.add_argument("--no-cards", action="store_true")
    a = ap.parse_args()
    if a.show is not None:
        return show(a.show)
    rep = vk.sync(full=a.full)
    delta = ", ".join(f"{k} {v}" for k, v in rep["delta"].items()) or "—"
    print(f"{rep['deps']} dependencies · changed upstream since last round: {delta} · "
          f"asked OSV about {rep['asked']} · opened {rep['fetched']} advisories")
    for repo, files in (rep.get("unpinned") or {}).items():
        for f, names in files.items():
            print(f"  ⚠️ {repo} {f}: {len(names)} unpinned line(s) not judged ({', '.join(names[:5])})")
    if rep["baseline"]:
        print(f"first round — {len(rep['exposures'])} exposure(s) recorded as the baseline")
        for e in vk.order(rep["exposures"])[:40]:
            print("  " + vk.line(e))
    else:
        for e in vk.order(rep["new"]):
            print("  🆕 " + vk.line(e))
        for e in vk.order(rep.get("now_blocking") or []):
            print(f"  ⬆️ blocking now ({e['why_now']}): " + vk.line(e))
        for e in rep["gone"]:
            print(f"  ✅ gone: {e['repo']} {e['package']}@{e['version']} {e['id']}")
    for err in rep["errors"]:
        print(f"  ❌ {err}")
    acted = []
    if not a.no_cards:
        try:
            acted = vk.fix_cards(rep)
            for d in acted:
                print(f"  🛡️ {d['group']}: {d['action']}" + (f" {d['card']}" if d.get("card") else "")
                      + (f" ({d['start']})" if d.get("start") else ""))
        except Exception as e:                   # noqa: BLE001 — the round's report stands
            print(f"  ❌ fix cards: {type(e).__name__}: {str(e)[:160]}")
    try:
        from core import vuln_results
        vuln_results.record_round(rep, acted)    # the round's result is kept, like a test run's
    except Exception as e:                       # noqa: BLE001
        print(f"  ⚠️ round not kept: {type(e).__name__}: {str(e)[:160]}")
    if rep["errors"]:
        return 1
    if (rep["new"] or rep.get("now_blocking")) and not rep["baseline"]:
        print(f"{len(rep['new'])} new exposure(s), {len(rep.get('now_blocking') or [])} blocking only now")
        return 3
    print(CLEAN_PHRASE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
