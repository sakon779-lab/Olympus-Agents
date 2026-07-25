"""Per-call token accounting — one row per LLM call, tagged by agent.

Ollama returns `prompt_eval_count` (input) and `eval_count` (output) plus durations in the
final streamed chunk; query_qwen used to just log them. Here we persist them so token spend
becomes a first-class, dashboard-able metric (which agent burns the most, tokens/sec, cost).

Writes to the same Postgres (payment_poc) that Grafana already reads for test results, so a
Grafana panel can query `agent_token_usage` directly. Best-effort: a DB failure never breaks
the agent — it just logs a warning.
"""
import logging
from core.config import settings

logger = logging.getLogger("TokenUsage")
_ensured = False

DDL = """
CREATE TABLE IF NOT EXISTS agent_token_usage (
    id               SERIAL PRIMARY KEY,
    ts               TIMESTAMPTZ DEFAULT now(),
    run_id           TEXT,
    issue_key        TEXT,
    agent            TEXT,
    model            TEXT,
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    total_duration_s REAL,
    eval_duration_s  REAL
)
"""
# add run_id / issue_key to pre-existing tables (older rows keep NULL — they predate tracking).
# project is derived from issue_key's prefix at query time (split_part(issue_key,'-',1)).
MIGRATE = ("ALTER TABLE agent_token_usage "
           "ADD COLUMN IF NOT EXISTS run_id TEXT, "
           "ADD COLUMN IF NOT EXISTS issue_key TEXT")


def _connect():
    import psycopg2
    return psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT,
                            dbname=settings.DB_NAME, user=settings.DB_USER,
                            password=settings.DB_PASSWORD, connect_timeout=8)


def ensure_table():
    """Create agent_token_usage if it doesn't exist (idempotent)."""
    global _ensured
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute(MIGRATE)
        _ensured = True
    finally:
        conn.close()


def record(agent, model, input_tokens, output_tokens, total_duration_s, eval_duration_s,
           run_id=None, issue_key=None):
    """Insert one call's token usage. Best-effort — never raises to the caller."""
    global _ensured
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                if not _ensured:
                    cur.execute(DDL)
                    cur.execute(MIGRATE)
                    _ensured = True
                cur.execute(
                    "INSERT INTO agent_token_usage "
                    "(run_id, issue_key, agent, model, input_tokens, output_tokens, "
                    "total_duration_s, eval_duration_s) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (run_id, issue_key, agent or "unknown", model,
                     int(input_tokens or 0), int(output_tokens or 0),
                     float(total_duration_s or 0), float(eval_duration_s or 0)))
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"token usage record failed (non-fatal): {e}")
