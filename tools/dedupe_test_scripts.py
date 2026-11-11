# -*- coding: utf-8 -*-
"""One TestScript per (test case, file in the QA repo) — clean up what the old keying left (10 Nov 2026).

TestScript nodes were keyed by the WRITER's local path, so one suite sat in the graph under five
spellings (Jenkins' ../qa-content/…, Artemis's and Athena's workspace clones,
D:\\Project\\qa-automation-repo, a bare relative path): 320 extra copies, plus 120 nodes for files
that are no longer on QA main (moved or deleted — tests/SCRUM-29.robot now lives in
payment_service/). sync_test_pipeline.repo_path keys new writes by the path from the repo root;
this tool brings the existing nodes to that key.

    python -m tools.dedupe_test_scripts            # dry run: what would change
    python -m tools.dedupe_test_scripts --apply    # back up to logs/kb_backups/, then change

Per node: its repo path is computed; a node whose file is not on QA origin/main is deleted; of
the nodes left for one (tc_uid, path) the newest (updated_at) is kept and renamed to the repo path,
the rest are deleted. A TestCase left with no script at all goes back to is_automated = false.
The backup holds every property but the embedding (re-creatable) and each node's IMPLEMENTS target.
"""
import json
import os
import subprocess
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

QA_REPO = os.getenv("DEDUPE_QA_REPO", "sakon779-lab/qa-automation-repo")
_MARKERS = ("tests/", "test_designs/", "resources/")


def rel_path(p: str) -> str:
    """The repo path of a stored file_path (no git: the clone it named may be gone)."""
    s = (p or "").replace("\\", "/")
    for m in _MARKERS:
        if s.startswith(m):
            return s
        i = s.find("/" + m)
        if i >= 0:
            return s[i + 1:]
    return s


def files_on_main(repo: str = QA_REPO) -> set:
    out = subprocess.run(["gh", "api", f"repos/{repo}/git/trees/main?recursive=1", "--jq",
                          ".tree[] | select(.type==\"blob\") | .path"],
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"cannot list {repo} main: {out.stderr.strip()[:200]}")
    return set(out.stdout.split())


def plan(rows: list, on_main: set, cases: dict = None) -> dict:
    """rows: [{id, tc_uid, file_path, updated_at}] → {rename: [(id, new)], delete: [id], stale: n, dup: n}
    cases: {KEY: {TC ids its suite on main runs}} — a script for a case its suite no longer has is
    stale too (11 Nov 2026: 11 ONODE scripts whose rows were retired from the CSV and the spec)."""
    groups, stale = {}, []
    for r in rows:
        rp = rel_path(r["file_path"])
        key, _, tc = (r.get("tc_uid") or "").partition("::")
        if rp not in on_main or (cases is not None and key in cases and tc not in cases[key]):
            stale.append(r["id"])
            continue
        groups.setdefault((r["tc_uid"], rp), []).append(r)
    rename, dup = [], []
    for (_u, rp), nodes in groups.items():
        nodes.sort(key=lambda n: n.get("updated_at") or 0, reverse=True)
        keep = nodes[0]
        if keep["file_path"] != rp:
            rename.append((keep["id"], rp))
        dup.extend(n["id"] for n in nodes[1:])
    return {"rename": rename, "delete": stale + dup, "stale": len(stale), "dup": len(dup),
            "kept": len(groups)}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    apply = "--apply" in argv
    from core.config import settings
    from neo4j import GraphDatabase
    on_main = files_on_main()
    d = GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with d.session() as s:
            rows = s.run("MATCH (t:TestScript) OPTIONAL MATCH (t)-[:IMPLEMENTS]->(tc:TestCase) "
                         "RETURN elementId(t) AS id, t.tc_uid AS tc_uid, t.file_path AS file_path, "
                         "t.updated_at AS updated_at, properties(t) AS props, "
                         "collect(tc.tc_uid) AS implements").data()
            # which cases each suite on QA main still runs (git, the same reader as the coverage check)
            from tools.check_kb_coverage import DEFAULT_QA_REPO, delivered_suites
            cases = {k: v["tcs"] for k, v in delivered_suites(DEFAULT_QA_REPO).items()}
            p = plan(rows, on_main, cases)
            print(f"TestScript {len(rows)} → keep {p['kept']} · delete {len(p['delete'])} "
                  f"({p['stale']} whose file or case is not on QA main, {p['dup']} duplicate copies) · "
                  f"rename {len(p['rename'])} to the repo path")
            stale_files = sorted({rel_path(r["file_path"]) for r in rows if r["id"] in set(p["delete"])
                                  and rel_path(r["file_path"]) not in on_main})
            print("files not on QA main:", ", ".join(stale_files[:12]) + (" …" if len(stale_files) > 12 else ""))
            if not apply:
                print("(dry run — nothing changed; --apply to do it)")
                return 0
            bdir = os.path.join(ROOT, "logs", "kb_backups")
            os.makedirs(bdir, exist_ok=True)
            bpath = os.path.join(bdir, f"testscripts_{datetime.now():%Y%m%d-%H%M%S}.json")
            with open(bpath, "w", encoding="utf-8") as f:
                json.dump([{"id": r["id"], "implements": r["implements"],
                            "props": {k: v for k, v in r["props"].items() if k != "embedding"}}
                           for r in rows], f, ensure_ascii=False, indent=0)
            print(f"backup: {bpath}")
            gone = set(p["delete"])
            touched = sorted({u for r in rows if r["id"] in gone for u in r["implements"]})
            s.run("UNWIND $ids AS id MATCH (t:TestScript) WHERE elementId(t) = id DETACH DELETE t",
                  ids=list(gone))
            s.run("UNWIND $rows AS r MATCH (t:TestScript) WHERE elementId(t) = r[0] SET t.file_path = r[1]",
                  rows=[list(x) for x in p["rename"]])
            res = s.run("UNWIND $u AS uid MATCH (tc:TestCase {tc_uid: uid}) "
                        "WHERE NOT ()-[:IMPLEMENTS]->(tc) SET tc.is_automated = false RETURN count(tc) AS n",
                        u=touched).single()["n"]
            n = s.run("MATCH (t:TestScript) RETURN count(t) AS n").single()["n"]
            print(f"done: {n} TestScripts now · {res} TestCase(s) back to is_automated=false (no script left)")
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
