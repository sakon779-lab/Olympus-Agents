"""Refresh ticket STATUS in the knowledge base straight from Jira — no LLM, no re-analysis.

    python -m tools.sync_ticket_status                 # every ticket already in the KB, every project
    python -m tools.sync_ticket_status PLRS-103        # one ticket
    python -m tools.sync_ticket_status --project SCRUM
    python -m tools.sync_ticket_status --check         # report drift, write nothing

Why this exists separately from tools/sync_jira_pipeline.py: that pipeline re-reads the whole
card and asks the model to re-extract business_logic / technical_spec / test_scenarios, so it
needs inference to be up and costs tokens per ticket. A card that merely moved To Do → Done has
the same description it always had; only one field is wrong. Re-running the full pipeline to fix
one string is the reason status drift kept getting deferred.

The drift is not cosmetic. Apollo answers "what is already done?" out of these two stores, so a
Done card that still reads To Do makes every downstream agent plan against a stale board — and
nothing in the pipeline noticed, because a status change produces no artifact for a gate to check.

Both stores are written because they disagree independently: Neo4j Ticket nodes are also MERGEd
by the test pipeline (which knows a key but not its status), so the graph can hold a ticket that
Postgres has never seen.
"""
import argparse
import sys

import core.network_fix  # noqa: F401
from core.config import settings

# This is Apollo's work — same reasoning as tools/sync_jira_pipeline.py. Claim the identity so a
# direct run cannot land in the anonymous "Common" bucket.
if getattr(settings, "CURRENT_AGENT_NAME", None) in (None, "", "Common"):
    settings.CURRENT_AGENT_NAME = "Apollo"

from neo4j import GraphDatabase  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from core.tools.jira_ops import _jira_api  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def fetch_jira_statuses(project: str) -> dict:
    """{issue_key: status_name} for every issue in the project, following Jira's paging."""
    base = settings.JIRA_URL.rstrip("/")
    jql = f"project%3D{project}%20ORDER%20BY%20key%20ASC"
    statuses, token = {}, None
    while True:
        url = f"{base}/rest/api/3/search/jql?jql={jql}&maxResults=100&fields=status"
        if token:
            url += f"&nextPageToken={token}"
        code, body = _jira_api("GET", url)
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"Jira search failed ({code}): {str(body)[:200]}")
        for issue in body.get("issues", []):
            statuses[issue["key"]] = issue["fields"]["status"]["name"]
        token = body.get("nextPageToken")
        # isLast is absent on older deployments; no token also means no next page.
        if not token or body.get("isLast"):
            break
    return statuses


def _postgres_drift(engine, jira: dict, only: set | None):
    """[(key, stored, current)] for rows in jira_knowledge whose status no longer matches Jira."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT issue_key, status FROM jira_knowledge")).fetchall()
    drift = []
    for key, stored in rows:
        if only and key not in only:
            continue
        current = jira.get(key)
        # A key Jira no longer returns (deleted, or moved project) is left alone — this tool
        # refreshes a field, it does not decide that a ticket stopped existing.
        if current and (stored or "") != current:
            drift.append((key, stored, current))
    return drift


def _neo4j_drift(driver, jira: dict, only: set | None):
    with driver.session() as session:
        rows = list(session.run("MATCH (t:Ticket) WHERE t.id IS NOT NULL "
                                "RETURN t.id AS key, t.status AS status"))
    drift = []
    for row in rows:
        key = row["key"]
        if only and key not in only:
            continue
        current = jira.get(key)
        if current and (row["status"] or "") != current:
            drift.append((key, row["status"], current))
    return drift


_CARD = r"^[A-Z][A-Z0-9]+-[0-9]+$"


def kb_projects(engine, driver) -> list:
    """Every project prefix that has a card in either store."""
    import re
    with engine.connect() as conn:
        keys = {r[0] for r in conn.execute(text("SELECT issue_key FROM jira_knowledge"))}
    with driver.session() as session:
        keys |= {r["k"] for r in session.run("MATCH (t:Ticket) WHERE t.id IS NOT NULL RETURN t.id AS k")}
    from core.project_epic import is_retired
    return sorted({k.split("-")[0] for k in keys if k and re.match(_CARD, k) and not is_retired(k)})


def sync_ticket_status(project: str = None, keys: list = None, check_only: bool = False) -> str:
    """project None = EVERY project that has a card in the KB. 11 Nov 2026: the default was
    "PLRS", and the KB sync daemon calls this with no project — so for months the status refresh
    and the status drift check covered PLRS alone (stopped since 4 Nov) and said "0 stale" while
    WM-21 read In Progress in a board that said Done. A project Jira will not list is named and
    skipped, never silently counted as clean."""
    only = set(keys) if keys else None
    engine = create_engine(settings.DATABASE_URI)
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    if keys:
        projects = sorted({k.split("-")[0] for k in keys})
    elif project:
        projects = [project]
    else:
        projects = kb_projects(engine, driver)
    jira, skipped = {}, []
    for p in projects:
        try:
            jira.update(fetch_jira_statuses(p))
        except RuntimeError as e:
            skipped.append(p)
            print(f"⚠️ {p}: {str(e)[:160]} — its tickets were not checked")
    if projects and len(skipped) == len(projects):
        engine.dispose()
        driver.close()
        raise RuntimeError(f"Jira listed none of {projects}")
    print(f"projects checked: {', '.join(p for p in projects if p not in skipped)}"
          + (f" · skipped: {', '.join(skipped)}" if skipped else ""))
    try:
        pg = _postgres_drift(engine, jira, only)
        neo = _neo4j_drift(driver, jira, only)

        for label, drift in (("postgres", pg), ("neo4j", neo)):
            print(f"\n{label}: {len(drift)} stale")
            for key, stored, current in sorted(drift, key=lambda d: d[0]):
                print(f"  {key:<12} {stored!r} -> {current}")

        if check_only:
            return f"CHECK ONLY — postgres {len(pg)} stale, neo4j {len(neo)} stale (nothing written)"

        if pg:
            with engine.begin() as conn:
                for key, _, current in pg:
                    conn.execute(text("UPDATE jira_knowledge SET status = :s WHERE issue_key = :k"),
                                 {"s": current, "k": key})
        if neo:
            with driver.session() as session:
                for key, _, current in neo:
                    session.run("MATCH (t:Ticket {id: $k}) SET t.status = $s", k=key, s=current)

        return f"✅ status refreshed — postgres {len(pg)}, neo4j {len(neo)}"
    finally:
        driver.close()
        engine.dispose()


def refresh_one(issue_key: str) -> str:
    """One card, Jira → both stores, right after an agent moved it — so the KB does not answer
    from the old board until the daemon's next 30-minute tick."""
    key = (issue_key or "").strip().upper()
    return sync_ticket_status(project=key.split("-")[0], keys=[key])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keys", nargs="*", help="issue keys; default = every ticket in the KB")
    parser.add_argument("--project", default=None, help="default: every project in the KB")
    parser.add_argument("--check", action="store_true", help="report drift, write nothing")
    args = parser.parse_args()

    project = args.project
    if args.keys:
        project = args.keys[0].split("-")[0]
    print(sync_ticket_status(project=project, keys=args.keys or None, check_only=args.check))
