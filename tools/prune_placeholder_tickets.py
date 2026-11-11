# -*- coding: utf-8 -*-
"""Ticket nodes no Jira card matches — find them, and remove them with what hangs off them (11 Nov 2026).

A writer that `MERGE`s a Ticket creates it when it is missing, so a key that is no card — a demo
fixture, a deleted card, a typo — leaves a Ticket with nothing but an id, and the nodes written
under it look like real knowledge of a real project. On 11 Nov: SCRUM-DEMO-1 (20 TestCases from
the Athena eval), SCRUM-999 (7 CodeNodes of dummy_payment.py, 6 claiming to implement SCRUM-30),
SCRUM-97/99 (deleted in Jira, 3 TestCases left).

    python -m tools.prune_placeholder_tickets            # dry run
    python -m tools.prune_placeholder_tickets --apply    # back up to logs/kb_backups/, then delete

A placeholder = a Ticket with no summary (Jira sync always writes one). Each is judged:
  junk       — not an issue key, or Jira answers 404     → removed with what hangs off it
  not synced — Jira has the card, the graph never synced it → kept; sync it (sync_jira_pipeline)
  unknown    — Jira did not answer                       → kept, never guessed
Removed with a junk ticket: its TestCases (VALIDATES) and their TestScripts, its CodeNodes
(BELONGS_TO, only when they belong to no other ticket) and their CodeChunks, its Assets.
check_kb_coverage reports both kinds every KB sync round.
"""
import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FIND = "MATCH (t:Ticket) WHERE t.summary IS NULL RETURN t.id AS id ORDER BY id"


def jira_status(key: str) -> str:
    """'exists' | 'gone' | 'unknown' — one GET per placeholder (there are few)."""
    import core.network_fix  # noqa: F401
    from core.config import settings
    from core.tools.jira_ops import _jira_api
    if not settings.JIRA_URL:
        return "unknown"
    code, _ = _jira_api("GET", f"{settings.JIRA_URL.rstrip('/')}/rest/api/3/issue/{key}?fields=summary")
    return "exists" if code == 200 else ("gone" if code == 404 else "unknown")


def classify(ids: list, jira=jira_status) -> dict:
    from core.card_keys import is_card_key
    out = {"junk": [], "not_synced": [], "unknown": []}
    for k in ids:
        st = "gone" if not is_card_key(k) else jira(k)
        out["junk" if st == "gone" else "not_synced" if st == "exists" else "unknown"].append(k)
    return out


_ATTACHED = """
MATCH (t:Ticket {id: $k})
OPTIONAL MATCH (tc:TestCase)-[:VALIDATES]->(t)
OPTIONAL MATCH (ts:TestScript)-[:IMPLEMENTS]->(tc)
OPTIONAL MATCH (c:CodeNode)-[:BELONGS_TO]->(t)
      WHERE NOT EXISTS { MATCH (c)-[:BELONGS_TO]->(o:Ticket) WHERE o.id <> $k }
OPTIONAL MATCH (c)-[:HAS_CHUNK]->(ch)
OPTIONAL MATCH (a:Asset)-[:ATTACHED_TO]->(t) WHERE NOT EXISTS { MATCH (a)-[:ATTACHED_TO]->(o:Ticket) WHERE o.id <> $k }
RETURN [x IN collect(DISTINCT t) + collect(DISTINCT tc) + collect(DISTINCT ts) + collect(DISTINCT c)
        + collect(DISTINCT ch) + collect(DISTINCT a) WHERE x IS NOT NULL | elementId(x)] AS ids
"""


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from core.tools.neo4j_ops import get_neo4j_driver
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            ids = [r["id"] for r in s.run(FIND)]
            cls = classify(ids)
            print(f"placeholder Tickets: {len(ids)} · junk {cls['junk']} · not synced {cls['not_synced']}"
                  f" · Jira did not answer {cls['unknown']}")
            plan = {k: s.run(_ATTACHED, k=k).single()["ids"] for k in cls["junk"]}
            for k, node_ids in plan.items():
                labels = s.run("UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
                               "RETURN labels(x)[0] AS l, count(*) AS n", ids=node_ids).data()
                print(f"  {k}: " + ", ".join(f"{r['n']} {r['l']}" for r in labels))
            if cls["not_synced"]:
                print("  not synced — sync them: python -c \"from tools.sync_jira_pipeline import "
                      "sync_ticket_to_knowledge_base as s; [s(k) for k in "
                      f"{cls['not_synced']!r}]\"")
            if "--apply" not in argv or not plan:
                print("(dry run — nothing changed; --apply to delete the junk)" if plan else "nothing to remove")
                return 0
            every = [i for v in plan.values() for i in v]
            rows = s.run("UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
                         "OPTIONAL MATCH (x)-[r]-(y) "
                         "RETURN i AS id, labels(x) AS labels, properties(x) AS props, "
                         "collect({type: type(r), out: startNode(r) = x, other: elementId(y), "
                         "other_labels: labels(y)}) AS rels", ids=every).data()
            bdir = os.path.join(ROOT, "logs", "kb_backups")
            os.makedirs(bdir, exist_ok=True)
            bpath = os.path.join(bdir, f"placeholder_tickets_{datetime.now():%Y%m%d-%H%M%S}.json")
            with open(bpath, "w", encoding="utf-8") as f:
                json.dump([dict(r, props={k: v for k, v in r["props"].items() if k != "embedding"})
                           for r in rows], f, ensure_ascii=False, indent=0, default=str)
            print(f"backup: {bpath}")
            n = s.run("UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i DETACH DELETE x "
                      "RETURN count(*) AS n", ids=every).single()["n"]
            print(f"done: {n} node(s) removed")
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
