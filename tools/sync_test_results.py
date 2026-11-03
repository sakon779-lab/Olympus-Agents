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


# ── infra-failure classification (SCRUM-57) ────────────────────────────────────────────────
# "รันที่ล่มเพราะ infra" ≠ "รันที่แดงยกกระดาน": ถ้าใช้ passed=0 เพียวๆ (heuristic แรก 2026-07-29)
# regression จริงที่ทำแอปพังทั้งแอปจะถูกติดธง infra แล้ว "latest verdict" โชว์เขียวเก่าค้างไว้ —
# อันตรายกลับด้านกับปัญหาเดิม. จึงต้องมีหลักฐาน infra ประกอบ: เทสตายเร็วผิดปกติ (ไม่ทันได้ทำงาน
# จริง — jenkins-19 ตายเคสละ ~0.01s) หรือ error ส่วนใหญ่เป็นภาษา "ต่อไม่ติด" ไม่ใช่ assertion.
_INFRA_ERR_RE = re.compile(
    r"connection\s*refused|connection\s*error|connectionerror|max retries exceeded"
    r"|failed to establish|no route to host|name or service not known|could not connect"
    r"|econnrefused|newconnectionerror|connection reset|timed?\s*out waiting for|502 bad gateway"
    r"|503 service|connection aborted", re.IGNORECASE)


def _classify_infra_failure(total: int, passed: int, rows: list) -> tuple:
    """(is_infra, reason) — infra ต่อเมื่อแดงยกกระดาน AND มีหลักฐานว่าตายก่อนถึงตัวเทส"""
    if total <= 0 or passed > 0:
        return False, None
    failed_rows = [r for r in rows if r["status"] == "FAIL"]
    if not failed_rows:
        return False, None
    durations = sorted(r["duration_s"] or 0 for r in failed_rows)
    median_dur = durations[len(durations) // 2]
    fast_death = median_dur <= 1.0
    infra_errs = sum(1 for r in failed_rows if _INFRA_ERR_RE.search(r["error_message"] or ""))
    err_majority = infra_errs >= max(1, len(failed_rows) // 2)
    if fast_death or err_majority:
        why = []
        if fast_death:
            why.append(f"median fail duration {median_dur:.2f}s (died before doing real work)")
        if err_majority:
            why.append(f"{infra_errs}/{len(failed_rows)} failures are connection-class errors")
        return True, "; ".join(why)
    # แดงยกกระดานแต่ error เป็น assertion จริง + ใช้เวลารันจริง = regression จริง ห้ามซ่อน
    return False, "all-red but failures look like real test verdicts (kept as latest)"


def _issue_key_from_source(source_path: str) -> str:
    """ดึง SCRUM-XX จากชื่อไฟล์ .robot (convention: tests/SCRUM-30.robot)"""
    if not source_path:
        return None
    # a case id (TC-001) has the same shape as a card key — never take it for one: Maestro puts
    # the flow's name in classname, and "TC-001 settings opens" became the card "TC-001"
    for m in re.finditer(r"([A-Z][A-Z0-9]+-\d+)", os.path.basename(str(source_path))):
        if not m.group(1).startswith("TC-"):
            return m.group(1)
    return None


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
    return _persist_run(rows, source=source, build_number=build_number, log_url=log_url,
                        started_at=started_at, duration_s=duration_s, total=stats.total,
                        passed=stats.passed, failed=stats.failed,
                        skipped=getattr(stats, "skipped", 0))


def _persist_run(rows: list, *, source: str, build_number, log_url, started_at, duration_s,
                 total: int, passed: int, failed: int, skipped: int = 0) -> dict:
    """Store one run — Postgres history + (TestRun)-[:EXECUTED]->(TestCase) + last_status —
    whatever runner produced the rows. Every rule (idempotent run id, infra-failure never
    overwrites the latest verdict, retention, the count must reconcile) lives here once."""
    from types import SimpleNamespace
    stats = SimpleNamespace(total=total, passed=passed, failed=failed, skipped=skipped)
    run_id = f"{source}-{build_number}" if build_number is not None else f"{source}-{uuid.uuid4().hex[:8]}"
    matched = [r for r in rows if r["tc_uid"]]
    unmatched = [r["test_name"] for r in rows if not r["tc_uid"]]

    infra_failure, infra_reason = _classify_infra_failure(stats.total, stats.passed, rows)
    if infra_failure:
        logger.warning(f"🚧 INFRA FAILURE run: {infra_reason} — recorded as history, "
                       f"latest verdicts stay untouched")
    elif infra_reason:
        logger.warning(f"🟥 {infra_reason}")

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

        # ── INFRA-FAIL FLAG (2026-07-29, refined SCRUM-57): รอบที่ล่มเพราะ environment ไม่ใช่
        # verdict ของโค้ด — ติดธงให้ทุก query "latest verdict" ข้าม (เคส jenkins-19: 0/31 เพราะ
        # DB port ดับ แต่กลายเป็นผลล่าสุดค้าง). ต้องมีหลักฐาน infra ประกอบ ไม่ใช่แค่ passed=0
        # — ดู _classify_infra_failure ว่าทำไม.
        conn.execute(text(
            "ALTER TABLE test_runs ADD COLUMN IF NOT EXISTS infra_failure BOOLEAN DEFAULT false"))
        conn.execute(text(
            "UPDATE test_runs SET infra_failure = :infra WHERE run_id = :rid"),
            {"rid": run_id, "infra": infra_failure})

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
                    r.total = $total, r.passed = $passed, r.failed = $failed,
                    r.infra_failure = $infra
            """, rid=run_id, src=source, build=build_number, url=log_url,
                started=started_at.isoformat(), dur=duration_s,
                total=stats.total, passed=stats.passed, failed=stats.failed,
                infra=infra_failure)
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
            # infra-fail run: เก็บ EXECUTED edge ไว้เป็นประวัติ แต่ห้ามทับ tc.last_status —
            # นั่นคือ "latest verdict" ที่ blast_radius / trace_code_impact / dashboard อ่าน
            # (jenkins-19 คือเคสที่ 0/31 จาก DB ดับไปทับ 31/31 ของบิลด์ก่อนหน้า)
            tc_update = "" if infra_failure else """,
                        tc.last_status = $status, tc.last_run_at = $started,
                        tc.robot_file = $robot_file, tc.robot_lineno = $robot_lineno"""
            for r in matched:
                session.run(f"""
                    MATCH (run:TestRun {{run_id: $rid}})
                    MATCH (tc:TestCase {{tc_uid: $tc_uid}})
                    MERGE (run)-[e:EXECUTED]->(tc)
                    SET e.status = $status, e.duration_s = $dur, e.error_message = $err,
                        e.robot_file = $robot_file, e.robot_lineno = $robot_lineno,
                        e.test_name = $test_name{tc_update}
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
    # tests that belong to no card (a harness self-test, a health probe) have nothing to link to;
    # the count to reconcile is the card tests, or every Playwright run would read DEGRADED
    card_tests = sum(1 for r in rows if r["tc_uid"])
    if len(matched) != card_tests:
        degraded.append(f"linked {len(matched)} of {card_tests} executed card test(s)")

    status_line = ("⚠️ DEGRADED — " + " | ".join(degraded)) if degraded else \
        f"✅ linked all {card_tests} executed card test(s)" + (
            f" ({len(unmatched)} test(s) belong to no card)" if unmatched else "")
    (logger.warning if degraded else logger.info)(status_line)

    return {"success": True, "run_id": run_id, "total": stats.total,
            "passed": stats.passed, "failed": stats.failed,
            "infra_failure": infra_failure, "infra_reason": infra_reason,
            "linked": len(matched), "unmatched": unmatched,
            "orphans": orphans, "degraded": bool(degraded), "status": status_line}



# ── Playwright (JSON reporter) ─────────────────────────────────────────────────────────────
# A Playwright suite's run of record is the QA repo's gate (`npx playwright test`), and nothing
# carried its verdicts into the graph: every ONODE case had last_status = null while its spec was
# green (3 Nov 2026). The project's playwright.config writes a JSON report next to the list one;
# this reads it into the SAME rows the Robot path builds, so both share one writer.
_PW_STATUS = {"passed": "PASS", "failed": "FAIL", "timedOut": "FAIL", "interrupted": "FAIL",
              "skipped": "SKIP"}


def parse_playwright_json(json_path: str) -> tuple:
    """(rows, meta) from a Playwright JSON report — one row per test, its LAST attempt's verdict
    (a retry that passed is a pass; `flaky` is still visible in the error-free row's duration)."""
    import json as _json
    with open(json_path, encoding="utf-8") as f:
        report = _json.load(f)
    rows = []

    def walk(suite, file_hint=None):
        file_name = suite.get("file") or file_hint
        for spec in suite.get("specs", []):
            spec_file = spec.get("file") or file_name or ""
            issue_key = _issue_key_from_source(spec_file)
            tc = re.search(r"(TC-\d+)", spec.get("title", ""))
            tc_id = tc.group(1) if tc else None
            for test in spec.get("tests", []):
                results = test.get("results") or []
                last = results[-1] if results else {}
                errs = last.get("errors") or ([last["error"]] if last.get("error") else [])
                message = " | ".join(str(e.get("message", "")) for e in errs if isinstance(e, dict))
                message = re.sub(r"\x1b\[[0-9;]*m", "", message)[:ERROR_MSG_LIMIT] or None
                rows.append({
                    "tc_uid": f"{issue_key}::{tc_id}" if (issue_key and tc_id) else None,
                    "tc_id": tc_id, "issue_key": issue_key, "test_name": spec.get("title", ""),
                    "status": _PW_STATUS.get(last.get("status"), "FAIL") if last else "SKIP",
                    "duration_s": round((last.get("duration") or 0) / 1000.0, 2),
                    "error_message": message,
                    "robot_file": spec_file, "robot_lineno": spec.get("line"),
                })
        for child in suite.get("suites", []):
            walk(child, file_name)

    for top in report.get("suites", []):
        walk(top)
    st = report.get("stats") or {}
    try:
        started = datetime.fromisoformat(str(st.get("startTime", "")).replace("Z", "+00:00"))
    except ValueError:
        started = datetime.now()
    meta = {"started_at": started, "duration_s": round((st.get("duration") or 0) / 1000.0, 2)}
    return rows, meta


def sync_playwright_results(json_path: str, source: str = "local",
                            build_number: int = None, log_url: str = None) -> dict:
    if not os.path.exists(json_path):
        return {"success": False, "error": f"File not found: {json_path}"}
    try:
        rows, meta = parse_playwright_json(json_path)
    except Exception as e:  # noqa: BLE001 — a broken report writes nothing
        return {"success": False, "error": f"Cannot parse Playwright JSON: {e}"}
    if not rows:
        return {"success": False, "error": "No tests found in the Playwright report"}
    passed = sum(r["status"] == "PASS" for r in rows)
    failed = sum(r["status"] == "FAIL" for r in rows)
    skipped = sum(r["status"] == "SKIP" for r in rows)
    return _persist_run(rows, source=source, build_number=build_number, log_url=log_url,
                        started_at=meta["started_at"], duration_s=meta["duration_s"],
                        total=len(rows), passed=passed, failed=failed, skipped=skipped)


# ── JUnit XML — the common report ──────────────────────────────────────────────────────────
# Every e2e stack writes it (Playwright `junit`, pytest --junitxml, Jest/Vitest, Maestro
# --format junit, Go, Gradle; Robot via --xunit) and every CI reads it (Jenkins, GitHub Actions,
# GitLab). So a new stack or a new CI needs no new parser here: N stacks + M CIs, not N × M.
# The richer native reports (Robot output.xml, Playwright JSON) stay — they carry more detail.
def parse_junit_xml(xml_path: str) -> tuple:
    """(rows, meta) from a JUnit XML report. The card key comes from the test's file, else its
    suite, else its classname; the TC id from the test name."""
    import xml.etree.ElementTree as ET
    root = ET.parse(xml_path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    rows, total_time, started = [], 0.0, None
    for suite in suites:
        stamp = suite.get("timestamp")
        if stamp and started is None:
            try:
                started = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                pass
        for case in suite.findall("testcase"):
            name = case.get("name", "")
            where = case.get("file") or suite.get("file") or suite.get("name") or case.get("classname") or ""
            issue_key = (_issue_key_from_source(where) or _issue_key_from_source(case.get("classname") or "")
                         or _issue_key_from_source(name))   # Maestro: the key rides in the flow name
            tc = re.search(r"(TC-\d+)", name)
            tc_id = tc.group(1) if tc else None
            failed = case.find("failure") if case.find("failure") is not None else case.find("error")
            skipped = case.find("skipped") is not None
            message = None
            if failed is not None:
                message = (failed.get("message") or failed.text or "").strip()
                message = re.sub(r"\x1b\[[0-9;]*m", "", message)[:ERROR_MSG_LIMIT] or None
            try:
                dur = float(case.get("time") or 0)
            except ValueError:
                dur = 0.0
            total_time += dur
            rows.append({
                "tc_uid": f"{issue_key}::{tc_id}" if (issue_key and tc_id) else None,
                "tc_id": tc_id, "issue_key": issue_key, "test_name": name,
                "status": "FAIL" if failed is not None else ("SKIP" if skipped else "PASS"),
                "duration_s": round(dur, 2), "error_message": message,
                "robot_file": where or None, "robot_lineno": None,
            })
    try:
        root_time = float(root.get("time") or 0)
    except ValueError:
        root_time = 0.0
    return rows, {"started_at": started or datetime.now(),
                  "duration_s": round(root_time or total_time, 2)}


def sync_junit_results(xml_path: str, source: str = "local",
                       build_number: int = None, log_url: str = None) -> dict:
    if not os.path.exists(xml_path):
        return {"success": False, "error": f"File not found: {xml_path}"}
    try:
        rows, meta = parse_junit_xml(xml_path)
    except Exception as e:  # noqa: BLE001 — a broken report writes nothing
        return {"success": False, "error": f"Cannot parse JUnit XML: {e}"}
    if not rows:
        return {"success": False, "error": "No test cases found in the JUnit report"}
    return _persist_run(rows, source=source, build_number=build_number, log_url=log_url,
                        started_at=meta["started_at"], duration_s=meta["duration_s"],
                        total=len(rows), passed=sum(r["status"] == "PASS" for r in rows),
                        failed=sum(r["status"] == "FAIL" for r in rows),
                        skipped=sum(r["status"] == "SKIP" for r in rows))


def sync_any_results(path: str, **kw) -> dict:
    """Pick the parser by the report itself: Playwright JSON, Robot output.xml, or JUnit XML."""
    if path.lower().endswith(".json"):
        return sync_playwright_results(path, **kw)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(2048)
    except OSError as e:
        return {"success": False, "error": str(e)}
    if "<robot " in head or "<robot>" in head:
        return sync_test_results(path, **kw)
    return sync_junit_results(path, **kw)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync a test run (Robot output.xml / Playwright JSON) into Postgres + Neo4j")
    parser.add_argument("xml_path", help="a run report: Robot output.xml, Playwright JSON, or JUnit XML (any stack)")
    parser.add_argument("--source", default="local", help="jenkins | local | artemis")
    parser.add_argument("--build", type=int, default=None, help="Jenkins build number")
    parser.add_argument("--log-url", default=None, help="link back to the build/log")
    args = parser.parse_args()

    r = sync_any_results(args.xml_path, source=args.source, build_number=args.build,
                         log_url=args.log_url)
    print(r)
    sys.exit(0 if r.get("success") else 1)
