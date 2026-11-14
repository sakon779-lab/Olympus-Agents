"""Put every card of a project under its epic — in Jira, in the KB, and the project's code with it.

    python -m tools.put_cards_under_epic ONODE --create-epic "[EPIC] Olympus Node Demo"   # dry run
    python -m tools.put_cards_under_epic ONODE --create-epic "[EPIC] ..." --apply
    python -m tools.put_cards_under_epic OLY --epic OLY-1 --apply

A project's KB starts from its epic (user, 12 Nov 2026): every card is a child of the epic, the
project's code BELONGS_TO the epic, and a card reaches code through IMPLEMENTS. The code mapper
reads the epic's children only (core.project_epic), so a card outside the epic is never linked to
code, and code bound to a card is never offered the project's other cards. That day ONODE had no
epic (its code belonged to up to 21 Story cards per node) and 17 OLY cards hung outside OLY-1.

With --apply, in order:
  1. Jira: create the epic (--create-epic) and set it as the parent of every card with none
     (epics and subtasks are left alone); the moved keys go to logs/kb_backups/ first
  2. KB: the epic and every moved card re-synced structurally (HAS_PARENT; no LLM — the daemon's
     next round does the full sync, since Jira now shows them updated)
  3. KB: CodeNodes of the project bound to a NON-epic ticket are re-bound to the epic
  4. KB: the exact-match backfill runs for every card of the epic (a card that names code links it)
Steps 2-4 only touch the graph; re-running is safe.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import core.network_fix  # noqa: E402,F401
from core.config import settings  # noqa: E402

BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "kb_backups")


def _issues(project: str) -> list:
    from core.tools.jira_ops import _jira_api
    base = settings.JIRA_URL.rstrip("/")
    out, token = [], None
    while True:
        body = {"jql": f"project = {project} ORDER BY key ASC",
                "fields": ["issuetype", "parent", "summary"], "maxResults": 100}
        if token:
            body["nextPageToken"] = token
        st, j = _jira_api("POST", f"{base}/rest/api/3/search/jql", body)
        if st != 200:
            raise RuntimeError(f"Jira search {project}: {st} {str(j)[:200]}")
        out += j.get("issues", [])
        token = j.get("nextPageToken")
        if not token or j.get("isLast"):
            return out


def plan(issues: list) -> dict:
    """{"epics": [...], "orphans": [...]} — an orphan is a card that is neither an epic nor a
    subtask and has no parent."""
    epics, orphans = [], []
    for i in issues:
        t = i["fields"]["issuetype"]
        if t.get("name") == "Epic" or t.get("hierarchyLevel") == 1:
            epics.append(i["key"])
        elif not t.get("subtask") and not i["fields"].get("parent"):
            orphans.append(i["key"])
    return {"epics": epics, "orphans": orphans}


def rebind_code(s, prefix: str, epic: str) -> int:
    """CodeNodes of `prefix` bound to a non-epic ticket → bound to `epic` (edges to cards dropped)."""
    nodes = [r["n"] for r in s.run(
        "MATCH (c:CodeNode)-[:BELONGS_TO]->(t:Ticket) WHERE t.id STARTS WITH $p "
        "AND coalesce(t.type,'') <> 'Epic' RETURN DISTINCT c.node_id AS n", p=f"{prefix}-")]
    for i in range(0, len(nodes), 500):
        s.run("UNWIND $ids AS nid MATCH (c:CodeNode {node_id: nid}) "
              "OPTIONAL MATCH (c)-[b:BELONGS_TO]->(t:Ticket) WHERE coalesce(t.type,'') <> 'Epic' "
              "DELETE b WITH DISTINCT c MATCH (e:Ticket {id: $e}) MERGE (c)-[:BELONGS_TO]->(e)",
              ids=nodes[i:i + 500], e=epic)
    return len(nodes)


def backfill(s, epic: str) -> int:
    from core.tools.neo4j_ops import backfill_implements_from_text
    linked = 0
    for r in s.run("MATCH (t:Ticket)-[:HAS_PARENT*1..2]->(:Ticket {id: $e}) "
                   "WHERE coalesce(t.type,'') <> 'Subtask' OPTIONAL MATCH (t)-[:HAS_CHUNK]->(ch) "
                   "RETURN t.id AS id, t.summary AS sm, collect(ch.text) AS chunks", e=epic).data():
        text = " ".join(filter(None, [r["sm"] or ""] + [c for c in r["chunks"] if c]))
        linked += backfill_implements_from_text(r["id"], epic, text)
    return linked


def main(argv: list) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    project = argv[0].upper()
    apply = "--apply" in argv
    epic = argv[argv.index("--epic") + 1].upper() if "--epic" in argv else None
    create = argv[argv.index("--create-epic") + 1] if "--create-epic" in argv else None
    p = plan(_issues(project))
    print(f"{project}: epics {p['epics']} · cards with no parent {len(p['orphans'])}: {p['orphans']}")
    if not epic and not create:
        if len(p["epics"]) != 1:
            print("name the epic (--epic KEY) or create one (--create-epic \"summary\")")
            return 2
        epic = p["epics"][0]
    if epic and epic not in p["epics"]:
        print(f"{epic} is not an epic of {project}")
        return 2
    if not apply:
        print(f"dry run — would put {len(p['orphans'])} cards under {epic or 'a new epic: ' + create}")
        return 0

    from core.tools.jira_ops import _jira_api, _text_to_adf, get_jira_issue
    base = settings.JIRA_URL.rstrip("/")
    if create:
        st, b = _jira_api("POST", f"{base}/rest/api/3/issue", {"fields": {
            "project": {"key": project}, "issuetype": {"name": "Epic"}, "summary": create,
            "description": _text_to_adf(
                f"The {project} project's epic: every card sits under it and the knowledge base binds "
                f"the project's code to it (a card reaches code through IMPLEMENTS).")}})
        if st != 201:
            print(f"❌ epic not created: {st} {str(b)[:300]}")
            return 1
        epic = b["key"]
        print(f"created {epic}")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    log = os.path.join(BACKUP_DIR, f"epic_parenting_{project}_{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(log, "w", encoding="utf-8") as f:
        json.dump({"project": project, "epic": epic, "created": bool(create), "cards": p["orphans"]}, f, indent=1)
    moved = []
    for k in p["orphans"]:
        st, b = _jira_api("PUT", f"{base}/rest/api/3/issue/{k}", {"fields": {"parent": {"key": epic}}})
        if st == 204:
            moved.append(k)
        else:
            print(f"  ❌ {k}: {st} {str(b)[:200]}")
    print(f"Jira: {len(moved)}/{len(p['orphans'])} cards under {epic} · log {log}")

    from core.tools.neo4j_ops import get_neo4j_driver, sync_ticket_to_graph
    synced = sum(1 for k in [epic] + moved if sync_ticket_to_graph(get_jira_issue(k)))
    print(f"KB: {synced} tickets re-synced (HAS_PARENT)")
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            print(f"KB: {rebind_code(s, project, epic)} CodeNodes re-bound to {epic}")
            print(f"KB: exact-match backfill linked {backfill(s, epic)} code nodes")
    finally:
        d.close()
    return 0 if len(moved) == len(p["orphans"]) else 1


if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    sys.exit(main(sys.argv[1:]))
