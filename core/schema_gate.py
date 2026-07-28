"""Shared schema gate — SQL in agent artifacts must reference tables/columns that EXIST.

Prometheus writes `setup`/`teardown` SQL in the design contract; Athena writes the same kind of
SQL in each test row's PreRequisites/Teardown. Both hallucinated the same way on PLRS-13 (an
invented `bookings` table with an `expired` column, when the entity lives in `reservations` and
"expired" is derived from `lock_expires_at`), and no LLM-side gate can see a database — so the
defect only surfaced downstream, in the deploy smoke and the robot run.

One implementation, imported by both agents (like core.rules_sandbox), so the two can never drift.
Best-effort by design: no `SCHEMA_DB_<PREFIX>` env or an unreachable DB → return no errors, because
an infra outage must never block designing or test-writing.

Per project, point the gate at that project's QA database:
    SCHEMA_DB_PLRS=postgresql://parking:parking@localhost:5438/parking
"""
import logging
import re

logger = logging.getLogger("SchemaGate")

_INSERT_RE = re.compile(r"INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)", re.IGNORECASE)
_TABLE_RE = re.compile(r"(?:TRUNCATE(?:\s+TABLE)?|DELETE\s+FROM|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)",
                       re.IGNORECASE)
# a statement may carry several SQL commands ("Execute SQL: INSERT ...; Execute SQL: INSERT ...")
_SPLIT_RE = re.compile(r";\s*|(?=\bExecute SQL:)", re.IGNORECASE)


def load_live_schema(issue_key: str):
    """{table: {columns}} for the project owning `issue_key`, or None when not checkable."""
    prefix = (issue_key or "").split("-")[0].upper()
    if not prefix:
        return None
    from core.config import env_value
    uri = env_value(f"SCHEMA_DB_{prefix}")
    if not uri:
        return None
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT table_name, column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public'")
                schema = {}
                for table, col in cur.fetchall():
                    schema.setdefault(table.lower(), set()).add(col.lower())
                return schema or None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"schema gate skipped — cannot read {prefix} schema: {e}")
        return None


def check_sql(statements, label: str, schema) -> list:
    """Validate SQL text against `schema`. Returns error strings that NAME the real schema, so the
    model can rewrite its own SQL on the retry (the feedback is the point, not just the rejection)."""
    if not schema or not statements:
        return []
    if isinstance(statements, str):
        statements = [statements]

    errors = []
    for raw in statements:
        if not isinstance(raw, str):
            continue
        for stmt in _SPLIT_RE.split(raw):
            if not stmt or not stmt.strip():
                continue
            m = _INSERT_RE.search(stmt)
            if m:
                table = m.group(1).lower()
                cols = [c.strip().strip('"').lower() for c in m.group(2).split(",") if c.strip()]
                if table not in schema:
                    errors.append(
                        f"{label}: table '{table}' does NOT exist in the project database. Real "
                        f"tables: {sorted(schema)}. Use the EXISTING entity's table — a follow-on "
                        f"story never invents a new one.")
                else:
                    unknown = [c for c in cols if c not in schema[table]]
                    if unknown:
                        errors.append(
                            f"{label}: table '{table}' has no column(s) {unknown}. Its real columns: "
                            f"{sorted(schema[table])}. A derived state (e.g. 'expired') is computed "
                            f"from real columns, never stored as one.")
                continue
            m = _TABLE_RE.search(stmt)
            if m:
                table = m.group(1).lower()
                if table not in schema:
                    errors.append(
                        f"{label}: table '{table}' does NOT exist in the project database. Real "
                        f"tables: {sorted(schema)}.")
    return errors
