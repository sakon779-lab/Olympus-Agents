"""Audit the code → card IMPLEMENTS links of every code epic, label where each came from, prune.

    python -m tools.audit_implements                     # report only
    python -m tools.audit_implements --label             # write r.source on every edge
    python -m tools.audit_implements --prune-overfire OLY,DECO   # back up + delete over-firing
    python -m tools.audit_implements --prune-generic DECO,MVPIT  # back up + delete generic AI links
    python -m tools.audit_implements --prune-semantic OLY        # back up + delete every AI link

Why (12 Nov 2026): a sample of 30 OLY links was right 11 times. Two sources write IMPLEMENTS and
the edge did not say which:
  exact     the card's text names the code (core.tools.neo4j_ops.match_code_identifiers) — true
            by construction once the 12 Nov rules hold (a name defined by > 2 nodes of the epic
            never links; a plain word links only when written as code)
  overfire  the OLD exact rule (any name >= 4 chars, word boundaries) explains it and the new one
            does not: `main` in 46 files, the word "Done" in a card's prose
  generic   semantic, on a plain-word name or an imports block (core.tools.neo4j_ops.semantic_linkable):
            11 of the 13 wrong AI links in a 50-link hand check of DECO + MVPIT, 3 of the 37 right
  commit    git blame credits the card whose commit wrote the lines (core.commit_links) — evidence,
            listed, never labelled or pruned here
  semantic  neither explains it: the LLM mapper picked it from vector candidates. On OLY it
            pinned code written for ONODE work onto broad early cards ("[INFRA] Setup File System
            & Git" held 50); a person judged half of them wrong.
Every delete writes its edges to logs/kb_backups/ first (restore: MERGE them back).
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.config import settings  # noqa: E402
from core.tools.neo4j_ops import (_MIN_IDENT_LEN, get_neo4j_driver, match_code_identifiers,  # noqa: E402
                                  semantic_linkable)

BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "kb_backups")


def old_rule(text: str, nodes: list) -> set:
    return {n["node_id"] for n in nodes if len(n["name"] or "") >= _MIN_IDENT_LEN and re.search(
        r"(?<![A-Za-z0-9_])" + re.escape(n["name"]) + r"(?![A-Za-z0-9_])", text)}


def classify_epic(s, epic: str) -> dict:
    """{"exact": [(node, ticket)], "overfire": [...], "semantic": [...]} for the epic's code."""
    nodes = s.run("MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id:$e}) "
                  "WHERE NOT coalesce(c.type,'') IN ['doc_section','module'] "
                  "RETURN c.node_id AS node_id, c.name AS name", e=epic).data()
    kinds = {r["n"]: (r["name"] or "", r["type"] or "") for r in s.run(
        "MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id:$e}) RETURN c.node_id AS n, c.name AS name, c.type AS type",
        e=epic)}
    # a `commit` edge is git's evidence (core.commit_links), never re-judged by text here: without
    # this it read as "semantic" and --label / --prune-semantic would rewrite or delete it
    edges = s.run("MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id:$e}) MATCH (c)-[r:IMPLEMENTS]->(t:Ticket) "
                  "WHERE coalesce(r.source, '') <> 'commit' "
                  "RETURN DISTINCT c.node_id AS n, t.id AS t", e=epic).data()
    tickets = sorted({r["t"] for r in edges})
    texts = {r["id"]: " ".join(filter(None, [r["sm"] or ""] + [c for c in r["chunks"] if c])) for r in s.run(
        "MATCH (t:Ticket) WHERE t.id IN $ids OPTIONAL MATCH (t)-[:HAS_CHUNK]->(ch) "
        "RETURN t.id AS id, t.summary AS sm, collect(ch.text) AS chunks", ids=tickets)}
    new_by_t, old_by_t = {}, {}
    for t, text in texts.items():
        new_by_t[t] = set(match_code_identifiers(text, nodes))
        old_by_t[t] = old_rule(text, nodes)
    out = {"exact": [], "overfire": [], "generic": [], "semantic": [],
           "commit": [(r["n"], r["t"]) for r in s.run(
               "MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id:$e}) MATCH (c)-[r:IMPLEMENTS]->(t:Ticket) "
               "WHERE r.source = 'commit' RETURN DISTINCT c.node_id AS n, t.id AS t", e=epic)]}
    for r in edges:
        n, t = r["n"], r["t"]
        if n in new_by_t.get(t, ()):
            out["exact"].append((n, t))
        elif n in old_by_t.get(t, ()):
            out["overfire"].append((n, t))
        elif not semantic_linkable(*kinds.get(n, ("", ""))):
            out["generic"].append((n, t))
        else:
            out["semantic"].append((n, t))
    return out


def _backup(kind: str, rows: list) -> str:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    p = os.path.join(BACKUP_DIR, f"implements_{kind}_{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump([{"code": n, "ticket": t, "kind": kind} for n, t in rows], f, ensure_ascii=False, indent=0)
    return p


def _delete(s, rows: list) -> int:
    n = 0
    for i in range(0, len(rows), 500):
        n += s.run("UNWIND $rows AS r MATCH (:CodeNode {node_id: r[0]})-[e:IMPLEMENTS]->(:Ticket {id: r[1]}) "
                   "DELETE e RETURN count(*) AS n", rows=[list(x) for x in rows[i:i + 500]]).single()["n"]
    return n


def _label(s, rows: list, source: str) -> None:
    for i in range(0, len(rows), 500):
        s.run("UNWIND $rows AS r MATCH (:CodeNode {node_id: r[0]})-[e:IMPLEMENTS]->(:Ticket {id: r[1]}) "
              "SET e.source = $src", rows=[list(x) for x in rows[i:i + 500]], src=source)


def main(argv: list) -> int:
    def opt(name):
        return set(argv[argv.index(name) + 1].upper().split(",")) if name in argv else set()
    prune_over, prune_sem, label = opt("--prune-overfire"), opt("--prune-semantic"), "--label" in argv
    prune_gen = opt("--prune-generic") | prune_sem
    d = get_neo4j_driver()
    over_rows, sem_rows, gen_rows, exact_all, sem_all = set(), set(), set(), set(), set()
    try:
        with d.session() as s:
            epics = [r["e"] for r in s.run("MATCH (:CodeNode)-[:BELONGS_TO]->(e:Ticket) "
                                           "RETURN e.id AS e, count(*) AS n ORDER BY n DESC")]
            print(f"{'epic':<10} {'exact':>6} {'commit':>6} {'overfire':>8} {'generic':>8} {'semantic':>8}")
            for epic in epics:
                c = classify_epic(s, epic)
                prefix = epic.split("-")[0]
                print(f"{epic:<10} {len(c['exact']):>6} {len(c['commit']):>6} {len(c['overfire']):>8} {len(c['generic']):>8} "
                      f"{len(c['semantic']):>8}")
                exact_all |= set(c["exact"])
                sem_all |= set(c["semantic"]) | set(c["generic"])
                if prefix in prune_gen:
                    gen_rows |= set(c["generic"])
                if prefix in prune_over:
                    over_rows |= set(c["overfire"])
                if prefix in prune_sem:
                    sem_rows |= set(c["semantic"])
            # a node bound to several epics (ONODE before 12 Nov) can be exact under one of them:
            # exact under ANY epic wins — never delete or mislabel it
            over_rows, sem_rows = sorted(over_rows - exact_all), sorted(sem_rows - exact_all)
            gen_rows = sorted(gen_rows - exact_all)
            if label:
                _label(s, sorted(exact_all), "exact")
                _label(s, sorted(sem_all - exact_all), "semantic")
            for kind, rows in (("overfire", over_rows), ("generic", gen_rows), ("semantic", sem_rows)):
                if rows:
                    path = _backup(kind, rows)
                    print(f"{kind}: removed {_delete(s, rows)} edges · backup {path}")
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
