"""Sync Robot Framework execution results (output.xml) into Postgres + Neo4j.

Push model — ผู้รันเป็นคนส่งเข้าหลังรันเสร็จ (Jenkins คือ runner หลัก จะได้มี build id อ้างอิง):
    python -m tools.sync_test_results <output.xml> --source jenkins --build 51 --log-url <BUILD_URL>

Design decisions (คุยกันไว้ 2026-07-07):
- เก็บราย test case + error message (ตัด 500 chars) — ไม่ลงถึงราย keyword
- Postgres: test_runs / test_case_results (สร้างตารางอัตโนมัติถ้ายังไม่มี) สำหรับสถิติ/trend
- Neo4j:   (TestRun)-[:EXECUTED {status}]->(TestCase {tc_uid}) สำหรับเดินกราฟ/impact
           + denormalize TestCase.last_status/last_run_at ให้ trace_code_impact ใช้เร็วๆ
- Run identity = (source, build_number) → sync ซ้ำ idempotent (ลบของเดิมก่อน insert)
- tc_uid = <issue_key จากชื่อไฟล์ .robot>::<TC-XXX จากชื่อ test> — ตรง composite key ของ TestCase
- TC ที่ resolve ไม่ได้: เก็บ SQL (ยังมีค่าเชิงสถิติ) แต่ไม่ผูกกราฟ + รายงาน unmatched
- output.xml เสีย → abort ทั้ง run ไม่เขียนครึ่งๆ กลางๆ
"""
import core.network_fix  # noqa: F401
import argparse
import logging
import os
import re
import sys
import uuid
from datetime import datetime

from robot.api import ExecutionResult
from sqlalchemy import create_engine, text
from neo4j import GraphDatabase

from core.config import settings

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s: %(message)s')
logger = logging.getLogger("SyncTestResults")

ERROR_MSG_LIMIT = 500

DDL = """
CREATE TABLE IF NOT EXISTS test_runs (
    run_id        VARCHAR PRIMARY KEY,
    source        VARCHAR NOT NULL,
    build_number  INTEGER,
    log_url       VARCHAR,
    started_at    TIMESTAMPTZ,
    duration_s    NUMERIC(10,2),
    total         INTEGER NOT NULL,
    passed        INTEGER NOT NULL,
    failed        INTEGER NOT NULL,
    skipped       INTEGER NOT NULL DEFAULT 0,
    synced_at     TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS test_case_results (
    id            SERIAL PRIMARY KEY,
    run_id        VARCHAR NOT NULL REFERENCES test_runs(run_id) ON DELETE CASCADE,
    tc_uid        VARCHAR,
    tc_id         VARCHAR,
    issue_key     VARCHAR,
    test_name     VARCHAR NOT NULL,
    status        VARCHAR NOT NULL,
    duration_s    NUMERIC(10,2),
    error_message TEXT,
    robot_file    VARCHAR,
    robot_lineno  INTEGER
);
CREATE INDEX IF NOT EXISTS ix_tcr_run_id ON test_case_results(run_id);
CREATE INDEX IF NOT EXISTS ix_tcr_issue_key ON test_case_results(issue_key);
-- ตารางเดิมที่สร้างก่อน SCRUM-51 ไม่มีสองคอลัมน์นี้ — CREATE TABLE IF NOT EXISTS ไม่ ALTER ให้
ALTER TABLE test_case_results ADD COLUMN IF NOT EXISTS robot_file VARCHAR;
ALTER TABLE test_case_results ADD COLUMN IF NOT EXISTS robot_lineno INTEGER;
"""


def _issue_key_from_source(source_path: str) -> str:
    """ดึง SCRUM-XX จากชื่อไฟล์ .robot (convention: tests/SCRUM-30.robot)"""
    if not source_path:
        return None
    m = re.search(r"([A-Z][A-Z0-9]+-\d+)", os.path.basename(str(source_path)))
    return m.group(1) if m else None


def _collect_tests(suite, rows):
    """เดิน suite tree เก็บผลราย test case"""
    issue_key = _issue_key_from_source(suite.source)
    for test in suite.tests:
        tc_match = re.search(r"(TC-\d+)", test.name)
        tc_id = tc_match.group(1) if tc_match else None
        tc_uid = f"{issue_key}::{tc_id}" if (issue_key and tc_id) else None
        rows.append({
            "tc_uid": tc_uid,
            "tc_id": tc_id,
            "issue_key": issue_key,
            "test_name": test.name,
            "status": test.status,          # PASS / FAIL / SKIP
            "duration_s": round(test.elapsedtime / 1000.0, 2),
            "error_message": (test.message or "")[:ERROR_MSG_LIMIT] or None,
            # SCRUM-51: reference ของสคริปต์เทส — ก่อนหน้านี้ path .robot อยู่ในมือ (suite.source)
            # แต่ใช้แค่แกะ issue key แล้วทิ้ง ทั้งที่มันคือหลักฐานว่า "ผลนี้มาจากสคริปต์ไหน"
            "robot_file": str(suite.source) if suite.source else None,
            "robot_lineno": getattr(test, "lineno", None),
        })
    for child in suite.suites:
        _collect_tests(child, rows)


def sync_test_results(xml_path: str, source: str = "local",
                      build_number: int = None, log_url: str = None) -> dict:
    if not os.path.exists(xml_path):
        return {"success": False, "error": f"File not found: {xml_path}"}

    # 1. Parse — ถ้าไฟล์เสีย abort ทันที ไม่เขียนอะไรเลย
    try:
        result = ExecutionResult(xml_path)
    except Exception as e:
        return {"success": False, "error": f"Cannot parse output.xml: {e}"}

    rows = []
    _collect_tests(result.suite, rows)
    if not rows:
        return {"success": False, "error": "No test cases found in output.xml"}

    stats = result.statistics.total
    started_at = result.suite.starttime  # '20260707 12:00:00.000'
    try:
        started_at = datetime.strptime(str(started_at), "%Y%m%d %H:%M:%S.%f")
    except Exception:
        started_at = datetime.now()
    duration_s = round(result.suite.elapsedtime / 1000.0, 2)

    run_id = f"{source}-{build_number}" if build_number is not None else f"{source}-{uuid.uuid4().hex[:8]}"
    matched = [r for r in rows if r["tc_uid"]]
    unmatched = [r["test_name"] for r in rows if not r["tc_uid"]]

    # 2. Postgres (idempotent: ลบ run เดิมก่อน)
    engine = create_engine(settings.DATABASE_URI)
    with engine.begin() as conn:
        for stmt in DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
        conn.execute(text("DELETE FROM test_runs WHERE run_id = :rid"), {"rid": run_id})
        conn.execute(text("""
            INSERT INTO test_runs (run_id, source, build_number, log_url, started_at,
                                   duration_s, total, passed, failed, skipped)
            VALUES (:rid, :src, :build, :url, :started, :dur, :total, :passed, :failed, :skipped)
        """), {"rid": run_id, "src": source, "build": build_number, "url": log_url,
               "started": started_at, "dur": duration_s, "total": stats.total,
               "passed": stats.passed, "failed": stats.failed,
               "skipped": getattr(stats, "skipped", 0)})
        for r in rows:
            conn.execute(text("""
                INSERT INTO test_case_results (run_id, tc_uid, tc_id, issue_key, test_name,
                                               status, duration_s, error_message,
                                               robot_file, robot_lineno)
                VALUES (:rid, :tc_uid, :tc_id, :issue_key, :test_name, :status, :dur, :err,
                        :robot_file, :robot_lineno)
            """), {"rid": run_id, "tc_uid": r["tc_uid"], "tc_id": r["tc_id"],
                   "issue_key": r["issue_key"], "test_name": r["test_name"],
                   "status": r["status"], "dur": r["duration_s"], "err": r["error_message"],
                   "robot_file": r.get("robot_file"), "robot_lineno": r.get("robot_lineno")})

        # ── INFRA-FAIL FLAG (user decision 2026-07-29): รอบที่ตกยกกระดาน (0 passed ทั้งที่มีเทส)
        # คือ environment พัง ไม่ใช่ verdict ของโค้ด — ติดธงไว้ให้ query "latest verdict" ข้ามได้
        # (เคส jenkins-19: 0/31 เพราะยิง DB port ที่ดับ แต่กลายเป็นผลล่าสุดค้างอยู่)
        conn.execute(text(
            "ALTER TABLE test_runs ADD COLUMN IF NOT EXISTS infra_failure BOOLEAN DEFAULT false"))
        conn.execute(text(
            "UPDATE test_runs SET infra_failure = (total > 0 AND passed = 0) WHERE run_id = :rid"),
            {"rid": run_id})

        # ── RETENTION (user decision 2026-07-29): เก็บผลล่าสุด ~1000 case-results — run ที่เก่ากว่า
        # เส้นนั้นถูกลบทั้ง run (ไม่ผ่า run กลางลำ; case rows หายตาม ON DELETE CASCADE)
        conn.execute(text("""
            DELETE FROM test_runs WHERE run_id IN (
                SELECT run_id FROM (
                    SELECT run_id, total,
                           SUM(total) OVER (ORDER BY started_at DESC, run_id) AS cum_cases
                    FROM test_runs
                ) ranked
                WHERE cum_cases - total >= 1000
            )
        """))
    logger.info(f"🗄️ Postgres: saved run {run_id} ({stats.passed}/{stats.total} passed)")

    # 3. Neo4j — ผูกเฉพาะ TC ที่ resolve tc_uid ได้
    driver = GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            session.run("""
                MERGE (r:TestRun {run_id: $rid})
                SET r.source = $src, r.build_number = $build, r.log_url = $url,
                    r.started_at = $started, r.duration_s = $dur,
                    r.total = $total, r.passed = $passed, r.failed = $failed
            """, rid=run_id, src=source, build=build_number, url=log_url,
                started=started_at.isoformat(), dur=duration_s,
                total=stats.total, passed=stats.passed, failed=stats.failed)
            # ลบ edge เดิมของ run นี้ก่อน (idempotent)
            session.run("MATCH (:TestRun {run_id: $rid})-[e:EXECUTED]->() DELETE e", rid=run_id)
            # ORPHANS: `matched` แปลว่าแกะ tc_uid จากชื่อไฟล์/ชื่อเทสได้ ไม่ได้แปลว่า TestCase node
            # มีอยู่จริง — `MATCH (tc:TestCase {tc_uid: …})` ที่ไม่เจอ node จะไม่ทำอะไรเลยแบบเงียบ
            # แล้ว log ก็รายงาน linked = len(matched) ซึ่งนับเกินจริง กราฟเลยค้างที่ 352 edge สาม
            # บิลด์ติดกัน (Jenkins รันจริง 364 → 412 → 432) โดยไม่มี error สักบรรทัด
            existing = {rec["u"] for rec in session.run(
                "MATCH (tc:TestCase) WHERE tc.tc_uid IN $uids RETURN tc.tc_uid AS u",
                uids=[r["tc_uid"] for r in matched])}
            orphans = sorted({r["tc_uid"] for r in matched if r["tc_uid"] not in existing})
            matched = [r for r in matched if r["tc_uid"] in existing]
            for r in matched:
                session.run("""
                    MATCH (run:TestRun {run_id: $rid})
                    MATCH (tc:TestCase {tc_uid: $tc_uid})
                    MERGE (run)-[e:EXECUTED]->(tc)
                    SET e.status = $status, e.duration_s = $dur, e.error_message = $err,
                        e.robot_file = $robot_file, e.robot_lineno = $robot_lineno,
                        e.test_name = $test_name,
                        tc.last_status = $status, tc.last_run_at = $started,
                        tc.robot_file = $robot_file, tc.robot_lineno = $robot_lineno
                """, rid=run_id, tc_uid=r["tc_uid"], status=r["status"],
                    dur=r["duration_s"], err=r["error_message"],
                    robot_file=r.get("robot_file"), robot_lineno=r.get("robot_lineno"),
                    test_name=r.get("test_name"),
                    started=started_at.isoformat())
    finally:
        driver.close()
    logger.info(f"🕸️ Neo4j: linked {len(matched)} results to TestCase nodes")

    if unmatched:
        logger.warning(f"⚠️ {len(unmatched)} test(s) not linked to graph (no SCRUM-XX/TC-XXX): {unmatched}")

    # THE COUNT HAS TO RECONCILE. Every earlier failure here was silent: the graph kept answering
    # "352/352 pass" for build 63, 64 and 65 while Jenkins ran 364, 412 and 432, because the run
    # node stores its own totals and the missing edges cost nothing to anyone reading the summary.
    # A dashboard that under-reports without saying so is worse than one that is down.
    degraded = []
    if orphans:
        by_card = {}
        for u in orphans:
            by_card.setdefault(u.split("::")[0], []).append(u)
        degraded.append(
            f"{len(orphans)} executed test(s) have NO TestCase node, so they are missing from the "
            f"graph: " + ", ".join(f"{k} ({len(v)})" for k, v in sorted(by_card.items())) +
            ". Their design CSV was never synced to the KB — run the test-design sync for those "
            f"tickets, then re-run this ingest.")
    if len(matched) != stats.total:
        degraded.append(f"linked {len(matched)} of {stats.total} executed test(s)")

    status_line = ("⚠️ DEGRADED — " + " | ".join(degraded)) if degraded else \
        f"✅ linked all {stats.total} executed test(s)"
    (logger.warning if degraded else logger.info)(status_line)

    return {"success": True, "run_id": run_id, "total": stats.total,
            "passed": stats.passed, "failed": stats.failed,
            "linked": len(matched), "unmatched": unmatched,
            "orphans": orphans, "degraded": bool(degraded), "status": status_line}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync Robot output.xml into Postgres + Neo4j")
    parser.add_argument("xml_path", help="path to output.xml")
    parser.add_argument("--source", default="local", help="jenkins | local | artemis")
    parser.add_argument("--build", type=int, default=None, help="Jenkins build number")
    parser.add_argument("--log-url", default=None, help="link back to the build/log")
    args = parser.parse_args()

    r = sync_test_results(args.xml_path, source=args.source,
                          build_number=args.build, log_url=args.log_url)
    print(r)
    sys.exit(0 if r.get("success") else 1)
