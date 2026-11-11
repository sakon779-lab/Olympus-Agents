"""Per-call token accounting — one row per LLM call, tagged by agent.

Ollama returns `prompt_eval_count` (input) and `eval_count` (output) plus durations in the
final streamed chunk; query_qwen used to just log them. Here we persist them so token spend
becomes a first-class, dashboard-able metric (which agent burns the most, tokens/sec, cost).

Writes to the same Postgres (database `olympus`) that Grafana already reads for test results, so a
Grafana panel can query `agent_token_usage` directly. Best-effort: a DB failure never breaks
the agent — it just logs a warning.
"""
import logging
from core.config import settings

logger = logging.getLogger("TokenUsage")
_ensured = False

DDL = """
CREATE TABLE IF NOT EXISTS agent_token_usage (
    id                  SERIAL PRIMARY KEY,
    ts                  TIMESTAMPTZ DEFAULT now(),
    run_id              TEXT,
    issue_key           TEXT,
    agent               TEXT,
    model               TEXT,
    provider            TEXT,
    input_tokens        INTEGER,
    cached_input_tokens INTEGER,
    output_tokens       INTEGER,
    total_duration_s    REAL,
    eval_duration_s     REAL
)
"""
# add run_id / issue_key to pre-existing tables (older rows keep NULL — they predate tracking).
# project is derived from issue_key's prefix at query time (split_part(issue_key,'-',1)).
#
# provider / cached_input_tokens exist so a PROVIDER SWITCH stays measurable:
#   provider            — rows predating it read as 'ollama' via COALESCE at query time; a hosted
#                         backend must pass it explicitly so the two eras can be compared.
#   cached_input_tokens — hosted APIs bill prompt-cache hits at a fraction of fresh input, and
#                         this ReAct loop resends a near-identical prefix every step, so the hit
#                         rate IS the cost. It cannot be reconstructed after the fact, which is
#                         why the column lands BEFORE any switch. Ollama has no equivalent and
#                         leaves it NULL.
MIGRATE = ("ALTER TABLE agent_token_usage "
           "ADD COLUMN IF NOT EXISTS run_id TEXT, "
           "ADD COLUMN IF NOT EXISTS issue_key TEXT, "
           "ADD COLUMN IF NOT EXISTS provider TEXT, "
           "ADD COLUMN IF NOT EXISTS cached_input_tokens INTEGER")


def _connect():
    import psycopg2
    return psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT,
                            dbname=settings.DB_NAME, user=settings.DB_USER,
                            password=settings.DB_PASSWORD, connect_timeout=8)


EXPECTED_COLUMNS = {"run_id", "issue_key", "provider", "cached_input_tokens"}


def _ensure_schema(cur):
    """Create the table if missing, and ALTER only when a column is genuinely absent.

    Running the ALTER unconditionally is what makes this dangerous: it needs ACCESS EXCLUSIVE on
    a table every agent writes to, so ANY concurrent reader holding the table (even an idle-in-
    transaction session) parks the ALTER — and every later query queues behind that waiting
    exclusive lock. One stray open transaction convoyed the whole database this way. Reading
    information_schema takes no such lock, so the common path (columns already there) never
    locks anything."""
    cur.execute("SELECT to_regclass('public.agent_token_usage')")
    if cur.fetchone()[0] is None:
        cur.execute(DDL)
        return
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='agent_token_usage'")
    have = {r[0] for r in cur.fetchall()}
    if EXPECTED_COLUMNS - have:
        logger.info(f"agent_token_usage missing {sorted(EXPECTED_COLUMNS - have)} — migrating")
        cur.execute(MIGRATE)


def ensure_table():
    """Create agent_token_usage if it doesn't exist (idempotent, lock-free when up to date)."""
    global _ensured
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            _ensure_schema(cur)
        _ensured = True
    finally:
        conn.close()


def run_total_tokens(run_id) -> int:
    """ยอด token ของ run หนึ่ง — ตัวตรวจ RUN_TOKEN_CAP อ่านก่อนทุก LLM call.
    fail-open: อ่านไม่ได้คืน 0 (ตัวเซฟเงินห้ามทำงานจริงล่ม).

    BILLED tokens, not raw ones (7 Nov 2026): a prompt-cache hit is billed at a fraction of fresh
    input (DeepSeek: 0.006 vs 0.30 per 1M = 2%), so it counts as RUN_CAP_CACHE_WEIGHT (0.02) of a
    token. With the context budget raised to the model's 1M window, a long round's history is
    mostly cache hits; ONODE-29's Hephaestus was halted at 4M raw tokens while the run had spent
    cents, and the cap that exists to stop a runaway loop stopped a working round."""
    if not run_id:
        return 0
    import os
    try:
        weight = float(os.getenv("RUN_CAP_CACHE_WEIGHT", "0.02"))
    except ValueError:
        weight = 0.02
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT COALESCE(SUM(input_tokens - COALESCE(cached_input_tokens, 0) "
                            "+ %s * COALESCE(cached_input_tokens, 0) + output_tokens), 0) "
                            "FROM agent_token_usage WHERE run_id = %s", (weight, run_id))
                return int(cur.fetchone()[0])
        finally:
            conn.close()
    except Exception:
        return 0


def record(agent, model, input_tokens, output_tokens, total_duration_s, eval_duration_s,
           run_id=None, issue_key=None, provider=None, cached_input_tokens=None):
    """Insert one call's token usage. Best-effort — never raises to the caller.

    provider / cached_input_tokens are for hosted backends: pass the provider name and the
    prompt-cache-hit token count the API reports, so spend stays comparable across a switch.
    Ollama supplies neither and leaves both NULL."""
    global _ensured
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                if not _ensured:
                    _ensure_schema(cur)
                    _ensured = True
                cur.execute(
                    "INSERT INTO agent_token_usage "
                    "(run_id, issue_key, agent, model, provider, input_tokens, "
                    "cached_input_tokens, output_tokens, total_duration_s, eval_duration_s) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (run_id, issue_key, agent or "unknown", model, provider,
                     int(input_tokens or 0),
                     None if cached_input_tokens is None else int(cached_input_tokens),
                     int(output_tokens or 0),
                     float(total_duration_s or 0), float(eval_duration_s or 0)))
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"token usage record failed (non-fatal): {e}")
