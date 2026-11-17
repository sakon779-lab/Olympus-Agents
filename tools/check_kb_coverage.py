# -*- coding: utf-8 -*-
"""Does the KB know what has shipped? A delivered card must be visible in the graph.

**Why (3 Nov 2026).** The chain never reads the KB's observational layer — CodeNodes, TestScripts,
last_status — so when every path into it broke (a hand-kept two-project table for code, Robot-only
suite and result syncs, a daemon dead since 26 Aug) nothing in the chain failed. ONODE shipped
five cards with 0 CodeNodes, 0 TestScripts and last_status null on all 82 cases, and the only
way to find out was to ask Apollo "what does changing passes.ts affect?" and get a confident
"nothing". A layer nobody on the critical path reads has to be checked by someone on purpose.

What "delivered" means here is decided by git, never by the KB itself:
  - a suite on the QA repo's origin/main (tests/**/<KEY>.robot | <KEY>.spec.*) → each of its
    TC ids must be a TestCase in the KB, automated (a TestScript implements it), with a verdict
    (last_status) — Jenkins pushes Robot's, Artemis pushes Playwright's
  - a project registered for code sync (DEV_REPO_URL_<PREFIX>, or a legacy pilot) that has
    published at least one design contract → it must have CodeNodes under its clone

    python -m tools.check_kb_coverage [QA_REPO]     # report only

exit code (feedback: a crash is not a finding): 0 = no gaps · 1 = gaps · 2 = could not check
"""
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"

# the tool's contract with run_kb_sync — it compares this exact text
CLEAN_PHRASE = "kb coverage 0 gaps"
# labels semantic search reads: every node of these must carry a vector
SEARCHABLE = ("Chunk", "CodeChunk", "CodeNode", "TestCase", "TestScript", "RobotKeyword")
DEFAULT_QA_REPO = os.getenv("KB_SYNC_QA_REPO", r"D:\WorkSpace\qa-automation-repo_Artemis")


def _git(repo: str, args: list, timeout: int = 120) -> str:
    r = subprocess.run(["git", "-C", repo] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout


def delivered_suites(qa_repo: str) -> dict:
    """{KEY: {"file": path, "tcs": {TC ids}}} for every suite on the QA repo's origin/main —
    read through git, so the clone's checked-out branch (often an agent's) does not matter."""
    from tools.reconcile_retired_cases import suite_key, suite_tc_ids
    from core.tools.git_ops import fetch_origin
    if not fetch_origin(qa_repo, "main"):
        raise RuntimeError("git fetch origin main: origin did not answer (after retries)")
    out = {}
    for path in _git(qa_repo, ["ls-tree", "-r", "--name-only", "origin/main", "tests"]).splitlines():
        key = suite_key(path)
        if not key or not re.match(r"^[A-Z][A-Z0-9]+-\d+$", key):
            continue
        text = _git(qa_repo, ["show", f"origin/main:{path}"])
        tcs = suite_tc_ids(path, text)
        if tcs:
            out.setdefault(key, {"file": path, "tcs": set()})["tcs"].update(tcs)
    return out


def code_targets() -> dict:
    """{PREFIX: clone path} for every project whose merged code should be in the graph."""
    from a2a.choreography import _CODESYNC_LEGACY, _codesync_target
    from core.contract_store import project_prefixes
    targets = {p: path for p, (path, _epic) in _CODESYNC_LEGACY.items()}
    for prefix in project_prefixes():
        if prefix and prefix not in targets:
            t = _codesync_target(f"{prefix}-1")
            if t:
                targets[prefix] = t[0]
    return targets


def scan(qa_repo: str) -> dict:
    """{"suites": n, "gaps": [(KEY, what, detail)]}"""
    from core.tools.neo4j_ops import get_neo4j_driver
    suites = delivered_suites(qa_repo)
    gaps = []
    driver = get_neo4j_driver()
    try:
        with driver.session() as s:
            for key in sorted(suites):
                want = suites[key]["tcs"]
                rows = {r["tc"]: r for r in s.run(
                    "MATCH (tc:TestCase)-[:VALIDATES]->(:Ticket {id: $k}) "
                    "RETURN tc.tc_id AS tc, tc.is_automated AS auto, tc.last_status AS st", k=key)}
                no_case = sorted(want - set(rows))
                no_script = sorted(t for t in want & set(rows) if not rows[t]["auto"])
                no_verdict = sorted(t for t in want & set(rows) if rows[t]["auto"] and not rows[t]["st"])
                if no_case:
                    gaps.append((key, "no TestCase", no_case))
                if no_script:
                    gaps.append((key, "no TestScript", no_script))
                if no_verdict:
                    gaps.append((key, "no verdict", no_verdict))
                # the other direction: a script for a case its suite no longer runs (11 Nov 2026:
                # 11 ONODE scripts outlived rows retired from both the CSV and the spec — search
                # still returned them as automated tests of the card)
                gone = sorted({r["tc"] for r in s.run(
                    "MATCH (t:TestScript) WHERE t.tc_uid STARTS WITH $p "
                    "RETURN split(t.tc_uid, '::')[1] AS tc",
                    p=f"{key}::")} - want - {None})
                if gone:
                    gaps.append((key, "stale TestScript", gone))
            for prefix, path in sorted(code_targets().items()):
                designed = s.run("MATCH (t:Ticket) WHERE t.id STARTS WITH $p AND t.id ENDS WITH '-DESIGN' "
                                 "RETURN count(t) AS n", p=f"{prefix}-").single()["n"]
                from core.config import env_value
                if not designed and not env_value(f"CODESYNC_EPIC_{prefix}"):
                    continue
                n = s.run("MATCH (c:CodeNode) WHERE c.file_path STARTS WITH $root RETURN count(c) AS n",
                          root=path).single()["n"]
                if not n:
                    gaps.append((prefix, "no CodeNodes", [path]))
            # the KB of a project starts from its epic (12 Nov 2026): code bound to a CARD, and a
            # card of a code-synced project outside every epic, both leave the code mapper blind
            # (ONODE's 782 nodes belonged to up to 21 Story cards each; 17 OLY cards hung outside
            # OLY-1 and the exact-match never read them)
            for r in s.run("MATCH (c:CodeNode)-[:BELONGS_TO]->(t:Ticket) WHERE coalesce(t.type,'') <> 'Epic' "
                           "RETURN t.id AS t, count(c) AS n ORDER BY t.id"):
                gaps.append((r["t"], "code bound to a non-epic", [f"{r['n']} CodeNodes"]))
            for prefix in sorted(code_targets()):
                loose = [r["id"] for r in s.run(
                    "MATCH (t:Ticket) WHERE t.id STARTS WITH $p AND NOT t.id ENDS WITH '-DESIGN' "
                    "AND NOT coalesce(t.type,'') IN ['Epic','Subtask','Design'] "
                    "AND NOT (t)-[:HAS_PARENT]->(:Ticket {type: 'Epic'}) "
                    "RETURN t.id AS id ORDER BY size(t.id), t.id", p=f"{prefix}-")]
                if loose:
                    gaps.append((prefix, "card outside its epic", loose))
            # a stored vector of another size matches nothing in the index: the node is invisible
            # to every semantic search while it looks fine (10 Nov 2026: 1,332 test nodes at 768)
            want = getattr(settings, "EMBEDDING_DIMS", 1024)
            for r in s.run("MATCH (n) WHERE n.embedding IS NOT NULL AND size(n.embedding) <> $d "
                           "RETURN labels(n)[0] AS label, size(n.embedding) AS dims, count(*) AS n",
                           d=want):
                gaps.append(("KB", f"{r['label']} vectors at {r['dims']} dims (want {want})", [str(r["n"])]))
            # a searchable node with NO vector is just as invisible (10 Nov 2026: all 516
            # RobotKeywords — Artemis's keyword search answered nothing, and no check said so)
            for label in SEARCHABLE:
                n = s.run(f"MATCH (n:{label}) WHERE n.embedding IS NULL RETURN count(n) AS n").single()["n"]
                if n:
                    gaps.append(("KB", f"{label} without a vector", [str(n)]))
            # a Ticket no Jira card matches, and a real card the graph never synced (11 Nov 2026:
            # SCRUM-DEMO-1 from an eval, SCRUM-999 from a dummy file, SCRUM-97/99 deleted in Jira,
            # SCRUM-6 an id with no content). Jira is asked only about these few; no answer = no gap.
            from tools.prune_placeholder_tickets import FIND, classify
            ids = [r["id"] for r in s.run(FIND)]
            if ids:
                cls = classify(ids, jira=jira_status)
                if cls["junk"]:
                    gaps.append(("KB", "placeholder Ticket", cls["junk"]))
                if cls["not_synced"]:
                    gaps.append(("KB", "Ticket not synced", cls["not_synced"]))
    finally:
        driver.close()
    return {"suites": len(suites), "gaps": gaps}


def jira_status(key: str) -> str:
    """Seam for the eval (no network); the real check is the prune tool's."""
    from tools.prune_placeholder_tickets import jira_status as real
    return real(key)


_FIX = {"no TestCase": "the design CSV never reached the graph — tools/sync_test_pipeline <KEY> <csv>",
        "no TestScript": "the suite never reached the graph — Artemis syncs it on a green run "
                         "(tools/sync_test_pipeline for a .robot / sync_spec_pipeline for a spec / "
                         "sync_flow_pipeline for each Maestro flow)",
        "placeholder Ticket": "a Ticket no Jira card matches (a fixture, a deleted card) and what was written under "
                              "it — python -m tools.prune_placeholder_tickets (dry run), then --apply (backs up first)",
        "Ticket not synced": "a real card the graph knows only by id — sync it: "
                             "tools/sync_jira_pipeline.sync_ticket_to_knowledge_base(<KEY>)",
        "stale TestScript":"a script for a case its suite on QA main no longer runs (the row was retired) — "
                            "python -m tools.dedupe_test_scripts (dry run), then --apply (backs up first)",
        "no verdict": "no run of this suite reached the graph — Jenkins (Robot) or Artemis's "
                      "run_project_checks (Playwright JSON) pushes results via tools/sync_test_results",
        "no CodeNodes": "merged code never reached the graph — the code.merged autosync, or "
                        "tools/sync_code_pipeline on the project's clone",
        "wrong dims": "vectors from another embedding model — find the writer whose EMBEDDING_MODEL "
                      "differs (get_text_embedding now refuses them), then re-embed in place: "
                      "python -m tools.migrate_graph_embeddings reembed",
        "code bound to a non-epic": "code belongs to the project's epic, never to a card — python -m "
                                    "tools.put_cards_under_epic <P> [--epic K] --apply (re-binds it); a project "
                                    "with several epics declares CODESYNC_EPIC_<P> first",
        "card outside its epic": "every card sits under the project's epic — python -m tools.put_cards_under_epic "
                                 "<P> [--epic K] (dry run), then --apply (writes Jira parents)",
        "no vector": "an embed failed when the node was written — re-embed in place: "
                     "python -m tools.migrate_graph_embeddings reembed (tickets, tests) / sweep (code); "
                     "RobotKeyword: python tools/robot_ingestor.py"}


def report(res: dict) -> str:
    gaps = res["gaps"]
    lines = [f"suites on QA main: {res['suites']}"]
    for key, what, detail in gaps:
        shown = ", ".join(detail[:6]) + (f" (+{len(detail) - 6} more)" if len(detail) > 6 else "")
        lines.append(f"  {key:<10} {what:<14} {shown}")
    for what in sorted({g[1] for g in gaps}):
        lines.append(f"  👉 {what}: {_FIX.get(what) or _FIX['no vector' if 'without a vector' in what else 'wrong dims']}")
    lines.append(CLEAN_PHRASE if not gaps else
                 f"⚠️ kb coverage {len(gaps)} gap(s) across {len({g[0] for g in gaps})} card(s)/project(s)")
    return "\n".join(lines)


def main() -> int:
    qa_repo = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_QA_REPO
    try:
        res = scan(qa_repo)
    except Exception as e:  # noqa: BLE001 — "could not check" is not "found a gap"
        print(f"❌ could not check KB coverage: {str(e)[:300]}")
        return 2
    print(report(res))
    return 0 if not res["gaps"] else 1


if __name__ == "__main__":
    sys.exit(main())
