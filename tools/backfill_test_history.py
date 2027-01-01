"""Refill Postgres test history from the KB, which keeps every run.

    python -m tools.backfill_test_history            # what it would add
    python -m tools.backfill_test_history --apply    # add it

Postgres `test_runs` / `test_case_results` kept the newest ~1000 case rows across all projects until
1 Jan 2027 (about three ONODE regressions), so Grafana's trend and Apollo's SQL saw only the last few
runs. Retention is now TEST_RESULTS_RETENTION_DAYS (180). This copies every KB TestRun inside that
window that Postgres does not hold, with each case the KB linked (status, duration, error, file:line)
from its EXECUTED edge. Insert only: a run Postgres already has is never touched. A test the run did
not link to a TestCase was never in the KB, so a backfilled run may hold fewer case rows than `total`.
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402


def kb_runs(since_iso: str, driver=None) -> list:
    from neo4j import GraphDatabase
    d = driver or GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with d.session() as s:
            return [dict(r) for r in s.run(
                """MATCH (r:TestRun) WHERE r.started_at >= $since
                   OPTIONAL MATCH (r)-[e:EXECUTED]->(tc:TestCase)
                   WITH r, collect(CASE WHEN tc IS NULL THEN NULL ELSE {uid: tc.tc_uid, tc_id: tc.tc_id,
                        status: e.status, dur: e.duration_s, err: e.error_message, file: e.robot_file,
                        line: e.robot_lineno, name: coalesce(e.test_name, tc.title, tc.tc_uid)} END) AS cases
                   RETURN properties(r) AS run, cases ORDER BY r.started_at""", since=since_iso)]
    finally:
        if driver is None:
            d.close()


def _int(v):
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def backfill(apply: bool = False, runs: list = None, engine=None) -> dict:
    import sqlalchemy as sa
    from tools.sync_test_results import DDL
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(settings.TEST_RESULTS_RETENTION_DAYS))
    found = runs if runs is not None else kb_runs(since.isoformat())
    e = engine or sa.create_engine(settings.DATABASE_URI)
    with e.begin() as c:
        for stmt in DDL.split(";"):
            if stmt.strip():
                c.execute(sa.text(stmt))
        c.execute(sa.text("ALTER TABLE test_runs ADD COLUMN IF NOT EXISTS infra_failure BOOLEAN DEFAULT false"))
        have = {r[0] for r in c.execute(sa.text("SELECT run_id FROM test_runs"))}
        todo = [f for f in found if f["run"].get("run_id") and f["run"]["run_id"] not in have]
        cases = sum(len([x for x in f["cases"] if x]) for f in todo)
        if apply:
            for f in todo:
                r = f["run"]
                c.execute(sa.text(
                    """INSERT INTO test_runs (run_id, source, build_number, log_url, started_at, duration_s,
                       total, passed, failed, skipped, infra_failure)
                       VALUES (:rid, :src, :b, :url, :at, :dur, :t, :p, :f, :s, :inf)"""),
                    {"rid": r["run_id"], "src": r.get("source") or "kb", "b": _int(r.get("build_number")),
                     "url": r.get("log_url"), "at": r.get("started_at"), "dur": r.get("duration_s"),
                     "t": _int(r.get("total")) or 0, "p": _int(r.get("passed")) or 0,
                     "f": _int(r.get("failed")) or 0, "s": _int(r.get("skipped")) or 0,
                     "inf": str(r.get("infra_failure")).lower() == "true"})
                for x in f["cases"]:
                    if not x:
                        continue
                    uid = x.get("uid") or ""
                    c.execute(sa.text(
                        """INSERT INTO test_case_results (run_id, tc_uid, tc_id, issue_key, test_name, status,
                           duration_s, error_message, robot_file, robot_lineno)
                           VALUES (:rid, :uid, :tc, :key, :name, :st, :dur, :err, :file, :line)"""),
                        {"rid": r["run_id"], "uid": uid or None, "tc": x.get("tc_id") or uid.split("::")[-1] or None,
                         "key": uid.split("::")[0] if "::" in uid else None, "name": str(x.get("name") or uid)[:500],
                         "st": x.get("status") or "UNKNOWN", "dur": x.get("dur"), "err": x.get("err"),
                         "file": x.get("file"), "line": _int(x.get("line"))})
    return {"kb_runs": len(found), "already": len(found) - len(todo), "added_runs": len(todo),
            "added_cases": cases, "applied": apply, "since": since.date().isoformat()}


if __name__ == "__main__":
    out = backfill(apply="--apply" in sys.argv)
    verb = "added" if out["applied"] else "would add"
    print(f"KB runs since {out['since']}: {out['kb_runs']} · already in Postgres: {out['already']} · "
          f"{verb}: {out['added_runs']} runs, {out['added_cases']} case rows")
