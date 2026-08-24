"""Blast-radius report — which OLD cards/tests a code change touches, walked from Neo4j.

Given the files a PR changed, walk the knowledge graph:
  changed file -> CodeNode(s) -> tickets they IMPLEMENT/BELONG_TO   (direct hit)
  changed CodeNode <-CALLS- caller CodeNodes -> callers' tickets    (ripple hit)
  impacted ticket <-VALIDATES- TestCase (+ last_status)             (what must stay green)
  TestCase <-IMPLEMENTS- TestScript                                 (which robot suites cover it)

Usage (run at merge time — part of the code.merged ritual):
    python -m tools.blast_radius PLRS-24 src/routers/lots.py [more files ...]
Prints a markdown report (post it on the PR / feed it to Themis). Exit code 0 always —
this is advisory, never a gate.
"""
import core.network_fix  # noqa: F401
import sys
from collections import defaultdict

from neo4j import GraphDatabase

from core.config import settings


def blast_radius(issue_key: str, changed_paths: list) -> str:
    paths = [p.replace("\\", "/").lstrip("./") for p in changed_paths]
    drv = GraphDatabase.driver(settings.NEO4J_URI,
                               auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    out = [f"## 💥 Blast radius — {issue_key}", ""]
    try:
        with drv.session() as s:
            rows = s.run(
                """
                MATCH (c:CodeNode)
                WHERE any(p IN $paths WHERE replace(c.file_path,'\\\\','/') ENDS WITH p)
                OPTIONAL MATCH (c)-[:IMPLEMENTS|BELONGS_TO]->(t:Ticket)
                  WHERE NOT coalesce(t.type,'') IN ['Epic','Subtask','Design','Deploy']
                OPTIONAL MATCH (caller:CodeNode)-[:CALLS]->(c)
                OPTIONAL MATCH (caller)-[:IMPLEMENTS|BELONGS_TO]->(ct:Ticket)
                  WHERE NOT coalesce(ct.type,'') IN ['Epic','Subtask','Design','Deploy']
                RETURN c.name AS fn, replace(c.file_path,'\\\\','/') AS fp,
                       collect(DISTINCT t.id) AS direct,
                       collect(DISTINCT {fn: caller.name, fp: replace(caller.file_path,'\\\\','/'),
                                         tickets: ct.id}) AS callers
                """, paths=paths).data()

            if not rows:
                out.append(f"_no CodeNode matched {paths} — graph may be behind "
                           f"(run code sync first)_")
                return "\n".join(out)

            direct_tickets, ripple = set(), defaultdict(set)
            touched = []
            for r in rows:
                touched.append(f"`{r['fn']}` ({r['fp'].split('/')[-1]})")
                direct_tickets.update(k for k in r["direct"] if k)
                for c in r["callers"]:
                    if c.get("fn"):
                        ripple[(c["fn"], (c.get("fp") or "?").split("/")[-1])].add(c.get("tickets"))

            out.append(f"**Changed functions ({len(touched)}):** " + ", ".join(sorted(set(touched))))
            impacted = {k for k in direct_tickets if k and k != issue_key
                        and not k.endswith(("-DESIGN", "-DEPLOY"))}
            caller_tickets = {t for ts in ripple.values() for t in ts
                              if t and t != issue_key and not t.endswith(("-DESIGN", "-DEPLOY"))}

            out.append("")
            out.append(f"**Older cards sharing this code (direct):** "
                       + (", ".join(sorted(impacted)) if impacted else "_none_"))
            if ripple:
                out.append(f"**Callers that ripple ({len(ripple)}):** "
                           + ", ".join(f"`{fn}` ({fp})" for fn, fp in sorted(ripple)[:10])
                           + (f" — via cards: {', '.join(sorted(caller_tickets))}" if caller_tickets else ""))
            impacted |= caller_tickets

            if impacted:
                tests = s.run(
                    """
                    MATCH (tc:TestCase)-[:VALIDATES]->(t:Ticket)
                    WHERE t.id IN $keys
                    OPTIONAL MATCH (ts:TestScript)-[:IMPLEMENTS]->(tc)
                    RETURN t.id AS card, count(DISTINCT tc) AS n,
                           sum(CASE WHEN tc.last_status = 'FAIL' THEN 1 ELSE 0 END) AS failing,
                           collect(DISTINCT replace(ts.file_path,'\\\\','/'))[..3] AS suites
                    ORDER BY card
                    """, keys=sorted(impacted)).data()
                out.append("")
                out.append("**Regression coverage that must stay green:**")
                out.append("")
                out.append("| Card | test cases | last failing | robot suite |")
                out.append("|---|---|---|---|")
                for t in tests:
                    suites = ", ".join(p.split("/")[-1] for p in t["suites"] if p) or "—"
                    flag = f"⚠️ {t['failing']}" if t["failing"] else "0"
                    out.append(f"| {t['card']} | {t['n']} | {flag} | {suites} |")
                covered = {t["card"] for t in tests}
                bare = impacted - covered
                if bare:
                    out.append("")
                    out.append(f"⚠️ **No test coverage in graph for:** {', '.join(sorted(bare))}")
            out.append("")
            out.append("_Advisory only — nightly regression is the enforcement._")
    finally:
        drv.close()
    return "\n".join(out)


def early_advisory(issue_key: str) -> str:
    """Design-time blast radius (จดไว้ 2026-07-30, ทำจริง 2026-08-24) — เดินกราฟจาก
    `files_to_touch` ของ contract ที่เพิ่ง publish แทน diff จริงที่ยังไม่มี.

    แม่นน้อยกว่ารอบ merge-time โดยธรรมชาติ (files_to_touch คือการเดา — PLRS-24 เคยชี้ main.py
    ผิดๆ) แต่เตือน "ใบนี้จะย่านเดียวกับการ์ดไหน" ได้ตั้งแต่ก่อนเขียนโค้ดบรรทัดแรก ซึ่งคือตอนที่
    การรู้ยังถูกอยู่. advisory เสมอ ไม่ block อะไร — คืน '' เมื่อไม่มีอะไรให้พูด."""
    import json
    import os
    from core.config import settings as _st
    path = os.path.join(_st.BASE_WORKSPACE_DIR, "design_contracts", f"{issue_key}.json")
    try:
        with open(path, encoding="utf-8") as f:
            files = json.load(f).get("files_to_touch") or []
    except Exception:
        return ""
    files = [f for f in files if isinstance(f, str) and f.strip()]
    if not files:
        return ""
    report = blast_radius(issue_key, files)
    header = (f"## 🔭 Early blast radius — {issue_key} (design-time)\n"
              f"_walked from the contract's `files_to_touch` (a PLAN, not a diff — treat as a "
              f"heads-up, the merge-time report is the accurate one)_\n")
    # ตัดหัว markdown เดิมของ blast_radius ออก กันซ้อนสองหัว
    body = report.split("\n", 1)[1] if report.startswith("## ") else report
    return header + body


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(0)
    if sys.argv[1] == "--early":
        print(early_advisory(sys.argv[2]) or "(no advisory — contract missing or no files_to_touch)")
        sys.exit(0)
    print(blast_radius(sys.argv[1], sys.argv[2:]))
