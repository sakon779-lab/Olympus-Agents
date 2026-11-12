"""Link every registered project's code to the cards whose commits wrote it (core.commit_links).

    python -m tools.link_from_commits ONODE                # dry run: counts + a sample to judge
    python -m tools.link_from_commits ONODE,OLY --sample 25
    python -m tools.link_from_commits all --apply          # write; AI guesses the evidence
                                                           # supersedes are backed up, then removed

The epic is core.project_epic.code_epic(P) (a project with no single epic is skipped, with the
reason); the repo is found from each CodeNode's own file_path, so a legacy clone works too. Blame
reads the checkout as it is — the KB's line numbers came from the same checkout.
"""
from __future__ import annotations

import json
import os
import random
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.commit_links import (KeyResolver, cards_for_nodes, delete_edges, epic_cards,  # noqa: E402
                               epic_nodes, superseded_guesses, write_links)
from core.project_epic import code_epic, epic_problem  # noqa: E402
from core.tools.neo4j_ops import get_neo4j_driver  # noqa: E402

BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "kb_backups")


def _projects(s, arg: str) -> list:
    if arg.lower() != "all":
        return [p.strip().upper() for p in arg.split(",") if p.strip()]
    return sorted({r["p"] for r in s.run("MATCH (:CodeNode)-[:BELONGS_TO]->(e:Ticket) "
                                         "RETURN DISTINCT split(e.id, '-')[0] AS p")})


def main(argv: list) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    apply = "--apply" in argv
    sample = int(argv[argv.index("--sample") + 1]) if "--sample" in argv else 0
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            for p in _projects(s, argv[0]):
                epic = code_epic(p)
                if not epic:
                    print(f"{p}: skipped — {epic_problem(p)}")
                    continue
                resolve = KeyResolver(epic_cards(s, epic))
                nodes = epic_nodes(s, epic)
                links = cards_for_nodes(nodes, resolve)
                resolve.save()
                stats = links.pop(None)
                pairs = sorted((n, c) for n, cs in links.items() for c in cs)
                have = {(r["n"], r["t"]): r["src"] for r in s.run(
                    "UNWIND $rows AS r MATCH (:CodeNode {node_id: r[0]})-[e:IMPLEMENTS]->(:Ticket {id: r[1]}) "
                    "RETURN r[0] AS n, r[1] AS t, coalesce(e.source, 'semantic') AS src",
                    rows=[list(x) for x in pairs]).data()}
                new = [x for x in pairs if x not in have]
                confirmed = {k: v for k, v in have.items()}
                print(f"{p} ({epic}): {len(nodes)} nodes · {stats['files']} files blamed · "
                      f"{len(links)} nodes credited · {len(pairs)} links "
                      f"(new {len(new)}, already exact {sum(v == 'exact' for v in confirmed.values())}, "
                      f"AI guess confirmed {sum(v == 'semantic' for v in confirmed.values())}) · "
                      f"bulk commits ignored {stats['skipped_bulk']} · keys not in the epic {stats['unresolved']}")
                if sample and pairs:
                    random.seed(1112)
                    for i, (n, c) in enumerate(random.sample(pairs, min(sample, len(pairs))), 1):
                        r = s.run("MATCH (x:CodeNode {node_id:$n}), (t:Ticket {id:$t}) "
                                  "RETURN x.name AS name, x.file_path AS f, t.summary AS ts", n=n, t=c).single()
                        f = "/".join((r["f"] or "").replace("\\", "/").split("/")[-2:])
                        print(f"  {i:>2}. {f} :: {r['name']}  ({links[n][c]} lines)\n      -> {c}: {(r['ts'] or '')[:110]}")
                if not apply:
                    continue
                write_links(s, links)
                stale = superseded_guesses(s, list(links))
                if stale:
                    os.makedirs(BACKUP_DIR, exist_ok=True)
                    path = os.path.join(BACKUP_DIR, f"implements_superseded_{p}_{datetime.now():%Y%m%d-%H%M%S}.json")
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump([{"code": n, "ticket": t, "kind": "semantic"} for n, t in stale], f,
                                  ensure_ascii=False, indent=0)
                    print(f"  wrote {len(pairs)} commit links · removed {delete_edges(s, stale)} AI guesses "
                          f"now superseded by evidence · backup {path}")
                else:
                    print(f"  wrote {len(pairs)} commit links")
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
