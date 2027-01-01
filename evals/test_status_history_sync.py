"""Status history: the KB sync round keeps jira_status_history current, by delta (1 Jan 2027, OLY-68).

Runs against a scratch database made on the same Postgres server and dropped at the end — the real
`olympus` database is never touched. Jira is faked.
  python evals/test_status_history_sync.py
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
import sqlalchemy as sa  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + ("" if ok else f"\n      {str(detail)[:400]}"))
    if not ok:
        FAILS.append(name)


def tr(key, old, new, at):
    return {"issue_key": key, "field_changed": "status", "old_value": old, "new_value": new,
            "changed_at": at, "changed_by": "Themis"}


JIRA = {
    "ONODE-72": [tr("ONODE-72", "To Do", "In Progress", "2026-11-19T11:40:00.000+0700"),
                 tr("ONODE-72", "In Progress", "In Review", "2026-11-19T11:48:00.000+0700"),
                 tr("ONODE-72", "In Review", "Done", "2026-11-21T11:40:00.000+0700")],
    "ONODE-73": [tr("ONODE-73", "To Do", "In Progress", "2026-11-19T11:41:00.000+0700"),
                 tr("ONODE-73", "In Progress", "Done", "2026-11-19T11:51:00.000+0700")],
    "OLY-9": [tr("OLY-9", "To Do", "Done", "2026-03-01T10:00:00.000+0700")],
    # moved between projects: Jira set it back to To Do and Done again, months after the work
    "ONODE-74": [tr("ONODE-74", "To Do", "In Progress", "2026-11-01T09:00:00.000+0700"),
                 tr("ONODE-74", "In Progress", "Done", "2026-11-02T09:00:00.000+0700"),
                 tr("ONODE-74", "Done", "To Do", "2026-12-11T13:10:00.000+0700"),
                 tr("ONODE-74", "To Do", "Done", "2026-12-11T13:12:00.000+0700")],
}
asked = []


def fetch(key):
    asked.append(key)
    if key == "ONODE-99":
        raise RuntimeError("404 from Jira")
    return JIRA.get(key, [])


url = sa.engine.make_url(settings.DATABASE_URI)
scratch = f"olympus_eval_{uuid.uuid4().hex[:8]}"
admin = sa.create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
with admin.connect() as c:
    c.execute(sa.text(f'CREATE DATABASE "{scratch}"'))
eng = sa.create_engine(url.set(database=scratch))
try:
    from knowledge_base.models import Base, JiraKnowledge, JiraStatusHistory
    from tools import sync_status_history as ssh
    Base.metadata.create_all(eng, tables=[JiraKnowledge.__table__, JiraStatusHistory.__table__])
    with eng.begin() as c:
        c.execute(sa.text(
            "INSERT INTO jira_knowledge (issue_key, issue_type, parent_key, summary, story_point) VALUES "
            "('ONODE-1', 'Epic', NULL, 'epic', NULL),"
            "('ONODE-72', 'Story', 'ONODE-1', 'cancel a pass', 3),"
            "('ONODE-73', 'Design', 'ONODE-72', 'design contract', NULL),"
            "('ONODE-99', 'Story', 'ONODE-1', 'gone from Jira', NULL),"
            "('ONODE-74', 'Story', 'ONODE-1', 'moved card', NULL),"
            "('OLY-9', 'Story', NULL, 'olympus card', 1),"
            "('ONODE-72-DESIGN', 'Design', NULL, 'the KB''s own contract row', NULL)"))
    # the view as it stood before today, six columns — the sync must extend it in place
    with eng.begin() as c:
        c.execute(sa.text(
            "CREATE VIEW ticket_cycle_times AS SELECT h.issue_key, k.summary, k.story_point, "
            "MIN(h.changed_at) FILTER (WHERE h.new_value = 'In Progress') AS started_at, "
            "MAX(h.changed_at) FILTER (WHERE h.new_value = 'Done') AS done_at, "
            "ROUND((EXTRACT(EPOCH FROM (MAX(h.changed_at) FILTER (WHERE h.new_value = 'Done') "
            "- MIN(h.changed_at) FILTER (WHERE h.new_value = 'In Progress'))) / 86400.0)::numeric, 2) "
            "AS cycle_days FROM jira_status_history h JOIN jira_knowledge k ON k.issue_key = h.issue_key "
            "WHERE h.field_changed = 'status' GROUP BY h.issue_key, k.summary, k.story_point"))

    print("1. a project backfill asks Jira once per card of that project, and lands every answer")
    out = ssh.sync_status_history(project="ONODE", engine=eng, fetch=fetch)
    check("only ONODE's cards were asked (the epic too; OLY-9 and the KB's ONODE-72-DESIGN row not)",
          sorted(asked) == ["ONODE-1", "ONODE-72", "ONODE-73", "ONODE-74", "ONODE-99"], asked)
    check("a card Jira will not answer for is named, the others still land",
          out["failed"] == ["ONODE-99"] and out["transitions"] == 9 and out["success"] is False, out)
    with eng.connect() as c:
        rows = {r[0]: r[1:] for r in c.execute(sa.text(
            "SELECT issue_key, cycle_days, issue_type, is_subtask FROM ticket_cycle_times ORDER BY 1"))}
    check("cycle time = first In Progress → the first Done after it, in days",
          float(rows["ONODE-72"][0]) == 2.0, rows)
    check("a card Jira set back to To Do and Done again (moved between projects) keeps its real 1 day",
          float(rows["ONODE-74"][0]) == 1.0, rows)
    check("the view now carries issue_type and is_subtask (extended in place, older view replaced)",
          rows["ONODE-72"][1:] == ("Story", False) and rows["ONODE-73"][1:] == ("Design", True), rows)

    print("2. a re-run rewrites a card's transitions, never doubles them")
    asked.clear()
    ssh.sync_status_history(["ONODE-72"], engine=eng, fetch=fetch)
    with eng.connect() as c:
        n = c.execute(sa.text("SELECT count(*) FROM jira_status_history WHERE issue_key='ONODE-72'")).scalar()
    check("ONODE-72 still has its 3 transitions", n == 3, n)

    print("3. the round's windowed run: only the cards Jira names; a key the KB lacks is skipped, not a crash")
    asked.clear()
    out = ssh.sync_status_history(["OLY-9", "NEW-1"], engine=eng, fetch=fetch)
    check("OLY-9 synced, NEW-1 (not in jira_knowledge) skipped without asking Jira",
          asked == ["OLY-9"] and out["skipped"] == ["NEW-1"] and out["success"], (asked, out))
    out = ssh.sync_status_history([], engine=eng, fetch=fetch)
    check("a quiet round (no status changed) asks nothing and succeeds", out["issues"] == 0 and out["success"], out)

    print("4. the window is a JQL status-change search; the round passes its own lookback")
    seen = {}
    import core.tools.jira_ops as jo
    real = jo.search_issue_keys
    jo.search_issue_keys = lambda where, **kw: seen.setdefault("where", where) and []
    try:
        ssh.changed_keys(26)
    finally:
        jo.search_issue_keys = real
    check("asks Jira for 'status CHANGED AFTER -26h'", seen.get("where") == 'status CHANGED AFTER "-26h"', seen)
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run_kb_sync.py"),
               encoding="utf-8").read()
    check("run_kb_sync runs it with the step's own lookback",
          '"tools.sync_status_history", "--since-hours", str(report["lookback_h"]["cycle"])' in src
          and '"cycle"' in src.split("WINDOWED =")[1].splitlines()[0])
finally:
    eng.dispose()
    with admin.connect() as c:
        c.execute(sa.text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
    admin.dispose()

print("\n" + ("✅ all passed" if not FAILS else f"❌ {len(FAILS)} failed: {FAILS}"))
sys.exit(1 if FAILS else 0)
