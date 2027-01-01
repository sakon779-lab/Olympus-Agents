"""Test history: Postgres keeps TEST_RESULTS_RETENTION_DAYS of runs, and the KB refills it (1 Jan 2027).

Runs against a scratch database made on the same Postgres server and dropped at the end — the real
`olympus` database is never touched.
  python evals/test_test_history_retention.py
"""
import datetime as dt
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


url = sa.engine.make_url(settings.DATABASE_URI)
scratch = f"olympus_eval_{uuid.uuid4().hex[:8]}"
admin = sa.create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
with admin.connect() as c:
    c.execute(sa.text(f'CREATE DATABASE "{scratch}"'))
eng = sa.create_engine(url.set(database=scratch))
try:
    from tools import backfill_test_history as bf
    from tools.sync_test_results import DDL
    now = dt.datetime.now(dt.timezone.utc)

    def run(rid, days_ago, cases):
        return {"run": {"run_id": rid, "source": "artemis", "started_at": (now - dt.timedelta(days=days_ago)).isoformat(),
                        "total": len(cases), "passed": sum(1 for x in cases if x["status"] == "PASS"),
                        "failed": sum(1 for x in cases if x["status"] != "PASS"), "infra_failure": False},
                "cases": cases}
    red = {"uid": "ONODE-72::TC-001", "tc_id": "TC-001", "status": "FAIL", "dur": 0.4, "name": "cancel",
           "err": 'violates foreign key constraint "q_fkey"', "file": "ONODE-72.spec.ts", "line": "37"}
    green = {"uid": "ONODE-86::TC-002", "tc_id": "TC-002", "status": "PASS", "dur": 0.1, "name": "read"}
    kb = [run("artemis-old", 10, [red, green]), run("artemis-new", 1, [green]), None]
    kb = [k for k in kb if k]

    print("1. backfill: dry run writes nothing, --apply inserts each missing run with its cases")
    out = bf.backfill(apply=False, runs=kb, engine=eng)
    with eng.connect() as c:
        n = c.execute(sa.text("SELECT count(*) FROM test_runs")).scalar()
    check("dry run counts and writes nothing", out["added_runs"] == 2 and out["added_cases"] == 3 and n == 0, out)
    out = bf.backfill(apply=True, runs=kb, engine=eng)
    with eng.connect() as c:
        rows = c.execute(sa.text("SELECT tc_uid, issue_key, status, error_message, robot_lineno FROM test_case_results "
                                 "WHERE run_id = 'artemis-old' ORDER BY tc_uid")).fetchall()
    check("the failed case keeps its card, status, error and line", rows[0][:5] ==
          ("ONODE-72::TC-001", "ONODE-72", "FAIL", 'violates foreign key constraint "q_fkey"', 37), rows)
    again = bf.backfill(apply=True, runs=kb, engine=eng)
    check("a run Postgres already holds is never added twice", again["added_runs"] == 0 and again["already"] == 2, again)

    print("2. retention: a run past TEST_RESULTS_RETENTION_DAYS leaves whole, a newer one stays")
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO test_runs (run_id, source, started_at, total, passed, failed) VALUES "
                          "('ancient', 'jenkins', now() - interval '200 days', 1, 1, 0)"))
        c.execute(sa.text("INSERT INTO test_case_results (run_id, test_name, status) VALUES ('ancient', 't', 'PASS')"))
    # the same statement sync_test_results runs after every run
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "sync_test_results.py"),
               encoding="utf-8").read()
    check("sync_test_results deletes by age, no longer by a case count",
          "make_interval(days => :d)" in src and "cum_cases" not in src)
    with eng.begin() as c:
        c.execute(sa.text("DELETE FROM test_runs WHERE started_at < now() - make_interval(days => :d)"),
                  {"d": int(settings.TEST_RESULTS_RETENTION_DAYS)})
        left = {r[0] for r in c.execute(sa.text("SELECT run_id FROM test_runs"))}
        orphans = c.execute(sa.text("SELECT count(*) FROM test_case_results WHERE run_id = 'ancient'")).scalar()
    check("the 200-day run and its cases are gone; the 10-day and 1-day runs stay",
          left == {"artemis-old", "artemis-new"} and orphans == 0, left)
    check("the default is 180 days", settings.TEST_RESULTS_RETENTION_DAYS == 180)
finally:
    eng.dispose()
    with admin.connect() as c:
        c.execute(sa.text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
    admin.dispose()

print("\n" + ("✅ all passed" if not FAILS else f"❌ {len(FAILS)} failed: {FAILS}"))
sys.exit(1 if FAILS else 0)
