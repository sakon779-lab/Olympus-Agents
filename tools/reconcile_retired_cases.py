"""Mark knowledge-base test cases whose robot suite no longer exists as retired.

    python -m tools.reconcile_retired_cases <qa-repo-path>            # report + write
    python -m tools.reconcile_retired_cases <qa-repo-path> --check    # report only

A card can retire a whole suite. PLRS-81 replaced the overnight flag with real timeline windows,
so PLRS-95 deleted tests/parking_service/PLRS-55.robot and PLRS-73.robot — 34 cases that are not
supposed to run again. The repo forgot them; the knowledge base did not. It still held all 34 with
`is_automated = true` and `last_status = 'FAIL'`, frozen at the build where they last ran red.

That is worse than missing data. Ask the KB "is PLRS-55 covered?" and it answers "17 automated
tests"; ask "what is failing?" and it answers with a red that no longer exists anywhere. Coverage
reads high and health reads low, both for suites that were deliberately deleted.

Deletion is deliberately not what happens here. The execution history is real — it says what those
cases did while they existed — so the nodes stay and gain `retired = true`, `is_automated = false`,
`last_status = 'RETIRED'`. Coverage stops counting them and status stops reporting their last red.

Two shapes of staleness, because retirement happens at two granularities:

  whole suite  — the .robot file is gone (PLRS-55, PLRS-73)
  single case  — the file is still there but no longer contains that TC id (PLRS-12 TC-004, which
                 PLRS-95 removed along with the overnight flag). That one had already lost its
                 `is_automated` flag and kept its last red anyway, so a suite-level sweep misses it.

A case that was never automated is NOT retired — a manual case has no suite to disappear from. The
single-case rule therefore only fires on cases carrying an execution result, which is proof they
used to run.

Safety: a directory holding fewer than MIN_SUITES suites is treated as a partial or wrong checkout
and the run aborts. Otherwise pointing this at an empty path would retire the entire test estate.
"""
import argparse
import glob
import io
import os
import re
import sys

import core.network_fix  # noqa: F401
from core.config import settings

if getattr(settings, "CURRENT_AGENT_NAME", None) in (None, "", "Common"):
    settings.CURRENT_AGENT_NAME = "Apollo"

from neo4j import GraphDatabase  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

MIN_SUITES = 5


_SPEC_NAME = re.compile(r"(.+?)\.spec\.[cm]?[jt]sx?$")
# Maestro (11 Nov 2026): ONE FLOW PER CASE, `tests/<svc>/<KEY>/<CaseID>.yaml` — the card is the
# folder, the case is the file. Reading only basenames made ONODE-14's 11 flows a "deleted suite"
# every daemon round, and the KB coverage check never looked at a mobile suite at all. The layout
# is defined once, in core/suite_files.
from core.suite_files import flow_case as _flow  # noqa: E402


def suite_key(filename: str):
    """The card key a suite file belongs to (`PLRS-9.robot`, `ONODE-8.spec.ts`,
    `ONODE-14/TC-001.yaml`), else None. Pass the PATH: a Maestro flow's key is its folder."""
    base = os.path.basename(filename)
    if base.endswith(".robot"):
        return os.path.splitext(base)[0]
    m = _SPEC_NAME.match(base)
    if m:
        return m.group(1)
    f = _flow(filename)
    return f[0] if f else None


def suite_tc_ids(filename: str, text: str) -> set:
    """The TC ids a suite defines — Robot: test names in column 1 open with the id; Playwright:
    `test("TC-001 …")`; Maestro: the flow's file name. One reader for every tool that asks
    "which cases does this suite run"."""
    if filename.endswith(".robot"):
        return set(re.findall(r"^(TC-\d+)", text, re.MULTILINE))
    f = _flow(filename)
    if f:
        return {f[1]}
    return {x.upper() for x in re.findall(r"""\btest(?:\.only)?\(\s*[`'"]\s*(TC-\d+)""", text, re.I)}


def _suites_on_disk(qa_repo: str) -> dict:
    """{issue_key: {TC ids the suite defines}} for every suite under tests/ — .robot and, since
    3 Nov 2026, Playwright specs: reading only .robot reported every ONODE suite as "deleted"
    (a real run would have retired 70+ green cases)."""
    root = os.path.join(qa_repo, "tests")
    if not os.path.isdir(root):
        raise SystemExit(f"❌ no tests/ directory under {qa_repo}")
    found = {}
    paths = (glob.glob(os.path.join(root, "**", "*.robot"), recursive=True)
             + glob.glob(os.path.join(root, "**", "*.spec.*"), recursive=True)
             + glob.glob(os.path.join(root, "**", "*.yaml"), recursive=True)
             + glob.glob(os.path.join(root, "**", "*.yml"), recursive=True))
    for path in paths:
        key = suite_key(path)
        if not key:
            continue
        try:
            text = io.open(path, encoding="utf-8").read()
        except Exception:
            text = ""
        found.setdefault(key, set()).update(suite_tc_ids(path, text))
    return found


def reconcile(qa_repo: str, check_only: bool = False) -> str:
    on_disk = _suites_on_disk(qa_repo)
    if len(on_disk) < MIN_SUITES:
        raise SystemExit(
            f"❌ only {len(on_disk)} suite(s) found under {qa_repo}/tests — refusing to run. "
            f"A partial checkout would retire suites that are alive.")
    print(f"suites on disk: {len(on_disk)}")

    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            rows = list(session.run("""
                MATCH (tc:TestCase)-[:VALIDATES]->(t:Ticket)
                WHERE coalesce(tc.retired, false) = false
                  AND (tc.is_automated = true OR tc.last_status IS NOT NULL)
                RETURN t.id AS key, tc.tc_id AS tc_id ORDER BY t.id, tc.tc_id"""))

            stale = []   # (issue_key, tc_id, why)
            for row in rows:
                key, tc_id = row["key"], row["tc_id"]
                if key not in on_disk:
                    stale.append((key, tc_id, "suite deleted"))
                elif tc_id and tc_id not in on_disk[key]:
                    stale.append((key, tc_id, "case removed from suite"))

            if not stale:
                return "✅ nothing to retire — every case in the KB still exists in a suite"

            by_ticket = {}
            for key, tc_id, why in stale:
                by_ticket.setdefault((key, why), []).append(tc_id)
            print(f"\nKB cases with no counterpart in the repo: {len(stale)}")
            for (key, why), ids in sorted(by_ticket.items()):
                shown = ", ".join(sorted(i for i in ids if i)[:6])
                more = "" if len(ids) <= 6 else f" (+{len(ids) - 6} more)"
                print(f"  {key:<12} {len(ids):>3}  {why:<24} {shown}{more}")

            if check_only:
                return f"CHECK ONLY — {len(stale)} case(s), nothing written"

            session.run("""
                UNWIND $pairs AS p
                MATCH (tc:TestCase {tc_id: p.tc})-[:VALIDATES]->(t:Ticket {id: p.key})
                SET tc.is_automated = false,
                    tc.retired = true,
                    tc.last_status = 'RETIRED'""",
                        pairs=[{"key": k, "tc": t} for k, t, _ in stale])
        tickets = sorted({k for k, _, _ in stale})
        return f"✅ retired {len(stale)} case(s) across {len(tickets)} ticket(s): {', '.join(tickets)}"
    finally:
        driver.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("qa_repo", help="path to the qa-automation-repo checkout")
    parser.add_argument("--check", action="store_true", help="report only, write nothing")
    args = parser.parse_args()
    print(reconcile(args.qa_repo, check_only=args.check))
