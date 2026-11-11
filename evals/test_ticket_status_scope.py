# -*- coding: utf-8 -*-
"""The status refresh covers every project in the KB, not only PLRS (11 Nov 2026).

sync_ticket_status defaulted to project="PLRS" and the KB sync daemon calls it with no project:
for months the status refresh and the status drift check covered PLRS alone (stopped since 4 Nov)
and reported "postgres 0 stale, neo4j 0 stale" while WM-21 read In Progress on a Done card and
SCRUM-6 had no status in the graph. Fakes for Jira, Postgres and Neo4j; no network.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tools.sync_ticket_status as sts  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


PG = {"PLRS-1": "Done", "WM-21": "In Progress", "ONODE-5": "Done", "ONODE-5-DESIGN": "Done"}
NEO = {"PLRS-1": "Done", "WM-21": "In Progress", "SCRUM-6": None, "ONODE-5": "Done"}
JIRA = {"PLRS": {"PLRS-1": "Done"}, "WM": {"WM-21": "Done"}, "SCRUM": {"SCRUM-6": "To Do"},
        "ONODE": {"ONODE-5": "Done"}}
asked = []


class _Rows(list):
    def fetchall(self):
        return list(self)


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, params=None):
        if params:
            PG[params["k"]] = params["s"]
            return []
        if "issue_key, status" in str(q):
            return _Rows(PG.items())
        return _Rows((k,) for k in PG)


class _Engine:
    def connect(self):
        return _Conn()

    def begin(self):
        return _Conn()

    def dispose(self):
        pass


class _Sess:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        if "SET t.status" in q:
            NEO[kw["k"]] = kw["s"]
            return []
        if "t.status AS status" in q:
            return [{"key": k, "status": v} for k, v in NEO.items()]
        return [{"k": k} for k in NEO]


class _Driver:
    def session(self):
        return _Sess()

    def close(self):
        pass


def _fetch(project):
    asked.append(project)
    if project == "GONE":
        raise RuntimeError("Jira search failed (400)")
    return JIRA.get(project, {})


sts.create_engine = lambda uri: _Engine()
sts.GraphDatabase = type("G", (), {"driver": staticmethod(lambda *a, **k: _Driver())})
sts.fetch_jira_statuses = _fetch

print("== no project = every project that has a card in either store ==")
out = sts.sync_ticket_status(check_only=True)
check("Jira was asked for ONODE, PLRS, SCRUM and WM (not just PLRS)",
      sorted(asked) == ["ONODE", "PLRS", "SCRUM", "WM"], asked)
check("WM-21 and SCRUM-6 are drift now", "postgres 1 stale, neo4j 2 stale" in out, out)
check("a -DESIGN row is not a project", "ONODE-5-DESIGN" not in str(asked))

print("\n== one card stays one project ==")
asked.clear()
sts.refresh_one("wm-21")
check("refresh_one asks only its own project", asked == ["WM"], asked)
check("…and writes both stores", PG["WM-21"] == "Done" and NEO["WM-21"] == "Done", (PG, NEO))

print("\n== a project Jira will not list is named, not counted clean ==")
asked.clear()
NEO["GONE-1"] = "To Do"
out = sts.sync_ticket_status(check_only=True)
check("the others are still checked", "SCRUM" in asked and "GONE" in asked, asked)
asked.clear()
raised = False
try:
    sts.sync_ticket_status(project="GONE", check_only=True)
except RuntimeError:
    raised = True
check("when Jira lists NONE of the projects the step fails loudly", raised)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
