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
_TABLE_RE = re.compile(r"(?:TRUNCATE(?:\s+TABLE)?|DELETE\s+FROM|UPDATE|SELECT\s+[^;]*?\bFROM)\s+([A-Za-z_][A-Za-z0-9_]*)",
                       re.IGNORECASE)
# a statement may carry several SQL commands ("Execute SQL: INSERT ...; Execute SQL: INSERT ...")
_SPLIT_RE = re.compile(r";\s*|(?=\bExecute SQL:)", re.IGNORECASE)
_ABS_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
# Columns compared in a WHERE clause — after WHERE *and* after each AND/OR that follows it.
# Anchoring only on WHERE checked the FIRST predicate and waved every later one through:
# `WHERE driver_id = 1 AND confirmed_at IS NOT NULL` passed the gate on a table that has no
# confirmed_at at all, and died as a live SQL error inside the robot run (PLRS-47).
_WHERE_COL_RE = re.compile(
    r"\b(?:WHERE|AND|OR)\s+([A-Za-z_]\w*)\s*(?:=|<|>|!=|<>|IS\b|NOT\s+IN\b|IN\b|LIKE\b)",
    re.IGNORECASE)


def _split_subqueries(stmt: str):
    """Peel parenthesised sub-SELECTs off `stmt`. Returns (outer_statement, [subqueries]).

    A scoped cleanup has to reach its own rows through a subquery — the parallel-safe teardown
    rule leaves no other way to say "the reservations belonging to MY user":

        DELETE FROM reservations WHERE driver_id IN (SELECT driver_id FROM users WHERE email = …)

    Scanning that whole string for WHERE-columns and judging them against `reservations` blames
    the outer table for `email`, which lives on `users`. So the sub-SELECT is lifted out and
    checked against ITS OWN table, and the outer statement is checked with the subquery replaced
    by a placeholder. Nesting is handled by depth counting; the simple no-subquery case comes back
    unchanged, so the PLRS-47/PLRS-20 strictness is untouched.
    """
    subs, out = [], []
    i, n = 0, len(stmt)
    while i < n:
        ch = stmt[i]
        if ch == "(":
            depth, j = 1, i + 1
            while j < n and depth:
                if stmt[j] == "(":
                    depth += 1
                elif stmt[j] == ")":
                    depth -= 1
                j += 1
            inner = stmt[i + 1:j - 1] if depth == 0 else stmt[i + 1:]
            if re.search(r"^\s*SELECT\b", inner, re.IGNORECASE):
                subs.append(inner)
                out.append(" ? ")          # the outer clause keeps its shape, loses the columns
            else:
                out.append(stmt[i:j])      # a value list like (1, 2) is not a subquery
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out), subs


def unique_columns(issue_key: str):
    """{(table, column)} the project's live QA database keeps UNIQUE (a single-column unique index or
    primary key), or None when it cannot be asked. A constant a seed stores in one of these collides
    with any row a dead run left behind (core: Athena's parallel-safety gate)."""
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
                cur.execute("""SELECT t.relname, a.attname FROM pg_index i
                               JOIN pg_class t ON t.oid = i.indrelid
                               JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = 'public'
                               JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = i.indkey[0]
                               WHERE i.indisunique AND i.indnatts = 1""")
                return {(str(t).lower(), str(c).lower()) for t, c in cur.fetchall()}
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — a database that cannot be asked decides nothing
        return None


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
                cur.execute("SELECT table_name, column_name, is_nullable, column_default "
                            "FROM information_schema.columns WHERE table_schema = 'public'")
                schema, required = {}, {}
                for table, col, nullable, default in cur.fetchall():
                    schema.setdefault(table.lower(), set()).add(col.lower())
                    # NOT NULL and no DB-side default (serial ids have nextval defaults) =
                    # every INSERT must supply it. SQLAlchemy client-side defaults (e.g.
                    # lots.hourly_rate) do NOT exist at the SQL level — raw seeds omit them
                    # and die with a NotNullViolation only at run time.
                    if nullable == "NO" and default is None:
                        required.setdefault(table.lower(), set()).add(col.lower())
                if not schema:
                    return None
                schema["__required__"] = required
                return schema
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"schema gate skipped — cannot read {prefix} schema: {e}")
        return None


def load_column_types(issue_key: str):
    """{(table, column): data_type} for the project's QA DB, or None when not checkable.

    load_live_schema deliberately keeps only column NAMES — every check built on it asks "does this
    column exist". Types answer a different question that cost a real bug: PLRS-104's contract
    declared vehicle_id an integer while vehicles.id is a uuid, and an int parser passes every
    SQLite unit test and 500s the moment Postgres refuses the cast. The pipeline had already paid
    for that lesson on PLRS-86 and had no way to carry it forward except a human remembering.
    """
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
                cur.execute("SELECT table_name, column_name, data_type "
                            "FROM information_schema.columns WHERE table_schema = 'public'")
                return {(t.lower(), c.lower()): d.lower() for t, c, d in cur.fetchall()} or None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"column types skipped — cannot read {prefix} types: {e}")
        return None


# What the contract SAYS a field is, reduced to the family the database cares about. Only these
# two families are worth judging: everything else (strings, datetimes, booleans) either coerces
# cleanly or fails identically on both engines, so a mismatch there is not a Postgres-only bug.
_DECLARED_INT_RE = re.compile(r"\b(?:int|integer|bigint|number|numeric id)\b", re.IGNORECASE)
_DECLARED_UUID_RE = re.compile(r"\buuid\b", re.IGNORECASE)


def _resolve_column(field: str, schema, fk_map):
    """Which (table, column) a request field name refers to, or None when it is not resolvable.

    Two conventions carry almost every case and neither guesses: a field that IS a real FK column
    on some table resolves through the FK map to that table's id, and `<thing>_id` resolves to
    `<thing>s.id` when such a table exists. Anything else is left alone — a gate that guesses is
    worse than no gate.
    """
    field = (field or "").strip().lower()
    if not field.endswith("_id"):
        return None
    if fk_map:
        for (table, column), referenced in fk_map.items():
            if column == field and (referenced, "id") in _columns_of(schema, referenced):
                return referenced, "id"
    stem = field[:-3]
    for candidate in (f"{stem}s", stem, f"{stem}es"):
        if schema and candidate in schema and "id" in schema[candidate]:
            return candidate, "id"
    return None


def _columns_of(schema, table):
    return {(table, c) for c in (schema or {}).get(table, set())}


def check_declared_types(fields: dict, issue_key: str, label: str) -> list:
    """Reject a declared field type that contradicts the live column it names.

    `fields` is {field_name: description}, exactly the shape a contract's `request` block has.
    Silent unless the description states a family AND the column states a different one — a
    description that says nothing about the type is not a defect, it is just terse.
    """
    if not isinstance(fields, dict) or not fields:
        return []
    schema = load_live_schema(issue_key)
    if not schema:
        return []
    types = load_column_types(issue_key)
    if not types:
        return []
    fk_map = load_fk_map(issue_key)

    errors = []
    for field, described in fields.items():
        target = _resolve_column(str(field), schema, fk_map)
        if not target:
            continue
        actual = types.get(target)
        if not actual:
            continue
        text = str(described)
        says_int = bool(_DECLARED_INT_RE.search(text))
        says_uuid = bool(_DECLARED_UUID_RE.search(text))
        if says_int == says_uuid:
            continue  # says both, or says neither — nothing to contradict
        if says_int and actual == "uuid":
            errors.append(
                f"{label}: '{field}' is declared as an integer, but {target[0]}.{target[1]} is a "
                f"uuid column. An integer parser passes every SQLite test (CHAR(36) compares "
                f"happily) and returns 500 on Postgres, which refuses the cast — PLRS-86 shipped "
                f"exactly that bug. Declare it a UUID string, and say that a value which is not a "
                f"well-formed UUID must get the SAME not-found answer as an unknown one, checked "
                f"BEFORE the value reaches any query.")
        elif says_uuid and actual in ("integer", "bigint", "smallint"):
            errors.append(
                f"{label}: '{field}' is declared as a UUID, but {target[0]}.{target[1]} is "
                f"{actual}. Declare it an integer — a UUID sent to an integer column is a 500 on "
                f"both engines, and the tests written against this contract would all seed the "
                f"wrong kind of id.")
    return errors


def load_fk_map(issue_key: str):
    """{(table, column): referenced_table} for the project's QA DB, or None when not checkable."""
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
                cur.execute("""
                    SELECT tc.table_name, kcu.column_name, ccu.table_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name
                    JOIN information_schema.constraint_column_usage ccu
                      ON tc.constraint_name = ccu.constraint_name
                    WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public'
                """)
                return {(t.lower(), c.lower()): ft.lower() for t, c, ft in cur.fetchall()} or None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"fk map skipped — cannot read {prefix} constraints: {e}")
        return None


def _split_values(raw: str) -> list:
    """Split a VALUES(...) inner string on top-level commas (quote- and paren-aware —
    `NOW() - INTERVAL '1 hour'` or nested function calls must stay one value)."""
    parts, buf, quote, depth = [], "", None, 0
    for ch in raw:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf += ch
        elif ch == "(":
            depth += 1
            buf += ch
        elif ch == ")":
            depth -= 1
            buf += ch
        elif ch == "," and depth == 0:
            parts.append(buf.strip())
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf.strip())
    return parts


_INSERT_HEAD_RE = re.compile(
    r"INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*VALUES\s*\(",
    re.IGNORECASE)


def _iter_inserts(text: str):
    """Yield (table, cols_str, values_str) per INSERT with the VALUES(...) scanned
    PAREN-BALANCED. The old regex `VALUES\\s*\\((.*?)\\)` stopped at the FIRST ')' — a
    `NOW() - INTERVAL` seed (mandatory since the timestamp gate) closed the match inside
    NOW() and hid every later column from the FK check (PLRS-15: sessions.reservation_id
    unchecked → ForeignKeyViolation reached runtime)."""
    for m in _INSERT_HEAD_RE.finditer(text):
        depth, quote, buf = 1, None, []
        for ch in text[m.end():]:
            if quote:
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            buf.append(ch)
        yield m.group(1), m.group(2), "".join(buf)


def check_fk_completeness(statements, label: str, fk_map) -> list:
    """Within ONE batch (a contract's setup list / one CSV row's PreRequisites), every INSERT that
    fills a foreign-key column with a concrete value must be PRECEDED by an INSERT into the
    referenced parent table. Seeding a child against parents that were never created FK-faults at
    run time (PLRS-13's CSV seeded `reservations` with driver_id/spot_id/lot_id = 1 and no parents
    → every robot test died on ForeignKeyViolation)."""
    if not fk_map or not statements:
        return []
    if isinstance(statements, str):
        statements = [statements]
    text = " ; ".join(s for s in statements if isinstance(s, str))

    errors = []
    seeded = set()
    seeded_explicit_dynid = {}  # table -> its INSERT set id=<dynamic_id> explicitly
    for raw_table, raw_cols, raw_vals in _iter_inserts(text):
        table = raw_table.lower()
        cols = [c.strip().strip('"').lower() for c in raw_cols.split(",") if c.strip()]
        vals = _split_values(raw_vals)
        colval = dict(zip(cols, vals))
        for col, val in zip(cols, vals):
            parent = fk_map.get((table, col))
            if not parent:
                continue
            if val.upper() in ("NULL", "DEFAULT"):
                continue
            if parent not in seeded:
                errors.append(
                    f"{label}: INSERT INTO {table} sets {col}={val} but this batch never seeds the "
                    f"parent table '{parent}' first. Add the parent INSERT(s) BEFORE the child — a "
                    f"child row referencing a parent that does not exist fails with a "
                    f"ForeignKeyViolation at run time.")
            elif "<dynamic_id>" in val and not seeded_explicit_dynid.get(parent, False):
                # PLRS-20: parents seeded with SERIAL ids while FKs referenced the random
                # <dynamic_id> — instant ForeignKeyViolation that the table-level check missed
                errors.append(
                    f"{label}: INSERT INTO {table} references {col}=<dynamic_id>, but the "
                    f"'{parent}' INSERT does NOT set an explicit id — a serial id (1, 2, ...) will "
                    f"never equal the random <dynamic_id>, so the FK fails at run time. Give the "
                    f"parent INSERT an explicit id: INSERT INTO {parent} (id, ...) VALUES "
                    f"(<dynamic_id>, ...).")
        seeded.add(table)
        seeded_explicit_dynid[table] = "<dynamic_id>" in colval.get("id", "")
    return errors


def dryrun_sql(issue_key: str, teardown, setup, pre=None) -> list:
    """EXECUTE teardown+setup against the project's live QA DB inside one rolled-back transaction —
    the definitive check no parser can match. PLRS-20's contract used `RETURNING id AS x` +
    SELECT-on-the-alias (valid-looking, semantically dead) and sailed through every static gate;
    psql killed it instantly. Teardown runs FIRST (mirrors Hermes) so leftover data never causes a
    false reject; ROLLBACK guarantees no side effects (sequences may advance — harmless).

    `pre` = the contract's declared schema_changes: applied FIRST inside the same rolled-back
    transaction, so setup SQL referencing a column that only exists after the migration ritual
    lands still validates (PLRS-26 subscription_fee — the chicken-egg the ritual exists to solve).
    Returns error strings (empty = executable)."""
    prefix = (issue_key or "").split("-")[0].upper()
    if not prefix:
        return []
    from core.config import env_value
    uri = env_value(f"SCHEMA_DB_{prefix}")
    if not uri:
        return []
    stmts = [s for s in (list(teardown or []) + list(setup or [])) if isinstance(s, str) and s.strip()]
    if not stmts:
        return []
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
    except Exception:
        return []  # DB unreachable → static gates already ran; never block on gate infra
    # A card whose changesets this database already RAN (Liquibase's databasechangelog names it)
    # has its schema_changes in the live schema: replaying them can only say "already exists".
    # ONODE-106 (29 Dec 2026): after the deploy, a revision that changed one sentence of
    # shared_state was refused four times — "constraint … already exists" — and the round ended
    # BLOCKED. The schema itself may not change after it ran (contract.schema_versioned).
    if pre:
        try:
            from core.migrations import applied_in
            if applied_in(issue_key, [uri]) is True:
                pre = []
        except Exception:  # noqa: BLE001 — unknown = replay as before
            pass
    try:
        cur = conn.cursor()
        for p in (pre or []):
            try:
                cur.execute(p)
            except Exception as e:
                return [f"schema_changes: statement FAILS against the live QA database — "
                        f"{' | '.join(str(e).splitlines()[:2])[:400]}\n    SQL: {str(p)[:180]}"]
        for i, stmt in enumerate(stmts):
            try:
                cur.execute(stmt)
            except Exception as e:
                which = "teardown" if i < len(teardown or []) else "setup"
                # keep the DETAIL line — for FK violations it names the missing parent row
                # (e.g. Key (driver_id)=(1) is not present in table "drivers"), which is the
                # exact fact the model needs to fix the seed; splitlines()[0] used to drop it.
                err = " | ".join(str(e).splitlines()[:2])[:400]
                hint = ("    Every FK the row references needs its parent INSERTed EARLIER in "
                        "setup (owners -> drivers -> lots -> spots -> reservations -> sessions).\n"
                        if "foreign key" in str(e).lower() else "")
                return [f"{which}: statement FAILS when actually executed against the live QA "
                        f"database — {err}\n    SQL: {stmt[:180]}\n{hint}"
                        f"    Rewrite it as PLAIN INSERTs (no RETURNING-alias/subselect tricks; "
                        f"parents first, serial ids implicit)."]
        return []
    finally:
        try:
            conn.rollback()
            conn.close()
        except Exception:
            pass


# --- Migration ritual (PLRS-26 subscription_fee was the forcing case) -------------------------
# A feature card that needs a NEW column declares it in the contract's `schema_changes` — a list
# of ADDITIVE-ONLY statements. The ritual: Prometheus validates+dryruns them at save time (and
# setup SQL validates AS IF they were applied); Hephaestus mirrors the column in models.py
# (create_all covers fresh dev/test DBs); Hermes EXECUTES them against the live QA DB at deploy,
# before the smoke — solving the create_all-never-ALTERs chicken-egg.

_ADDITIVE_RE = re.compile(
    r"^\s*(?:ALTER\s+TABLE\s+[A-Za-z_]\w*\s+ADD\s+COLUMN\b"
    r"|CREATE\s+TABLE\b"
    r"|CREATE\s+(?:UNIQUE\s+)?INDEX\b"
    # DROP CONSTRAINT is the one non-additive statement that cannot invalidate anything: removing
    # a constraint only WIDENS what the table accepts, so no existing row stops being legal and no
    # delivered card's INSERT starts failing. (DROP COLUMN and RENAME really do break readers and
    # stay forbidden.) It is still a real decision — PLRS-106 dropped UNIQUE on drivers.email
    # because a card that relied on it would break — so the contract must justify it in
    # breaking_changes, which validate_schema_changes enforces separately.
    r"|ALTER\s+TABLE\s+[A-Za-z_]\w*\s+DROP\s+CONSTRAINT\b"
    # ADD CONSTRAINT … CHECK … NOT VALID narrows what NEW writes may store and leaves every
    # existing row alone, so nothing delivered breaks and the deploy cannot crash on old data
    # (validate_schema_changes requires the NOT VALID). ONODE-12: the blue team's DB backstop
    # `CHECK (length(btrim(txn_id)) > 0)` had no way in — the gate refused it, Prometheus moved it to
    # a migrations/ file nothing runs, and the deployed table never got it (Artemis TC-014 red).
    r"|ALTER\s+TABLE\s+[A-Za-z_]\w*\s+ADD\s+CONSTRAINT\s+[A-Za-z_]\w*\s+CHECK\b"
    # ADD CONSTRAINT … FOREIGN KEY … NOT VALID, for the same reason as CHECK: every NEW write is
    # checked and no existing row is judged, so the deploy cannot crash on old data. Its one other
    # effect, a DELETE of the parent now refused, is contract.fk_vs_parent_deletes's to judge.
    # ONODE-102 (26 Dec 2026): contract.declared_keys_created demands the statement that creates a
    # declared key while this gate refused every FOREIGN KEY — no contract could pass both, and
    # Prometheus sent the same refused save seven times until max_steps.
    r"|ALTER\s+TABLE\s+[A-Za-z_]\w*\s+ADD\s+CONSTRAINT\s+[A-Za-z_]\w*\s+FOREIGN\s+KEY\b"
    # OLY-54 (29 Dec 2026): a function, a trigger and an idempotent fill of a table this contract
    # creates. ONODE-104's first design — a shared parent table pass_registry kept in step with
    # passes and passes_quarantine by triggers, its existing ids filled once — was right and could
    # not be delivered: none of the three had a way in, so Prometheus wrote "the triggers written by
    # hand in the changeset file", which the developer's Definition of Done forbids. Each form has
    # its own conditions in validate_schema_changes (`_procedural_problems`).
    r"|CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\b"
    r"|CREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\b"
    r"|DROP\s+TRIGGER\s+IF\s+EXISTS\b"
    r"|INSERT\s+INTO\b)",
    re.IGNORECASE)

# ── OLY-54: procedural schema (functions, triggers, a backfill) ───────────────────────────────
_FUNCTION_RE = re.compile(r"^\s*CREATE\s+(OR\s+REPLACE\s+)?FUNCTION\s+([A-Za-z_][\w.]*)\s*\(", re.I)
_DOLLAR_BODY_RE = re.compile(r"(\$[A-Za-z_]*\$)(.*?)\1", re.S)
_TRIGGER_RE = re.compile(
    r"^\s*CREATE\s+(OR\s+REPLACE\s+)?TRIGGER\s+([A-Za-z_]\w*)\s+.*?\bON\s+([A-Za-z_]\w*)\b"
    r".*?\bEXECUTE\s+(?:FUNCTION|PROCEDURE)\s+([A-Za-z_][\w.]*)\s*\(", re.I | re.S)
_DROP_TRIGGER_RE = re.compile(r"^\s*DROP\s+TRIGGER\s+IF\s+EXISTS\s+([A-Za-z_]\w*)\s+ON\s+([A-Za-z_]\w*)\b", re.I)
_INSERT_TARGET_RE = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_]\w*)\b", re.I)
_ON_CONFLICT_NOTHING_RE = re.compile(r"\bON\s+CONFLICT\b[^;]*?\bDO\s+NOTHING\b", re.I | re.S)
_CREATED_TABLE_RE = re.compile(r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_]\w*)", re.I)
# what a function body WRITES — reads are free; a write to a delivered table is a data change
_BODY_WRITE_RE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+(?:ONLY\s+)?([A-Za-z_]\w*)", re.I)
# plpgsql's dynamic SQL — a string the gate cannot read is a write it cannot judge
_DYNAMIC_SQL_RE = re.compile(r"\bEXECUTE\s+(?!FUNCTION\b|PROCEDURE\b)", re.I)


def created_tables(stmts) -> set:
    """Tables these statements CREATE — the tables a contract owns outright, whose rows and
    triggers change no delivered card's behaviour."""
    return {m.group(1).lower() for s in stmts or [] if isinstance(s, str)
            for m in [_CREATED_TABLE_RE.match(s)] if m}


def function_body(stmt: str) -> str:
    """The dollar-quoted body of a CREATE FUNCTION statement, "" when it has none."""
    m = _DOLLAR_BODY_RE.search(stmt or "")
    return m.group(2) if m else ""


def _reason_names(breaking_changes, table: str) -> bool:
    """Does a breaking_changes entry name `table`? A trigger on a delivered table changes what
    every write to it does, so the reason must say which table it is about."""
    import json as _json
    text = _json.dumps(breaking_changes or [], ensure_ascii=False).lower()
    return re.search(rf"\b{re.escape(table.lower())}\b", text) is not None


def _procedural_problems(stmts, breaking_changes) -> list:
    """The conditions on a function, a trigger and a backfill (OLY-54). [] when none applies."""
    stmts = [s for s in stmts or [] if isinstance(s, str) and s.strip()]
    mine = created_tables(stmts)
    errors = []
    for i, s in enumerate(stmts):
        short = " ".join(s.split())[:160]
        m = _FUNCTION_RE.match(s)
        if m:
            if not m.group(1):
                errors.append(f"schema_changes: write 'CREATE OR REPLACE FUNCTION' so the statement can run "
                              f"again on a database that already has it. Offending: {short}")
            body = function_body(s)
            if not body:
                errors.append(f"schema_changes: a function's body is dollar-quoted (AS $$ … $$) — the "
                              f"changeset generator keeps a $$ body in one changeset. Offending: {short}")
            if re.search(r"--", body):
                errors.append(f"schema_changes: no `--` comment inside a function body — the generator writes "
                              f"each statement on one line, where a comment would swallow the rest of the "
                              f"body. Put the explanation in notes. Offending: {short}")
            if _DYNAMIC_SQL_RE.search(body):
                errors.append(f"schema_changes: a function body may not use EXECUTE (dynamic SQL) — what it "
                              f"writes cannot be read until it runs. Offending: {short}")
            foreign = sorted({w.group(1).lower() for w in _BODY_WRITE_RE.finditer(body)} - mine)
            if foreign:
                errors.append(f"schema_changes: function {m.group(2)} writes {', '.join(foreign)}, which this "
                              f"contract does not create. A function may READ any table but WRITE only the "
                              f"tables this contract's own CREATE TABLE makes — changing rows of a delivered "
                              f"table is a person's decision, never a contract's. Offending: {short}")
            continue
        m = _TRIGGER_RE.match(s)
        if m:
            table = m.group(3).lower()
            if table not in mine and not _reason_names(breaking_changes, table):
                errors.append(f"schema_changes: trigger {m.group(2)} fires on {table}, a delivered table — it "
                              f"changes what every write to {table} does, so a 'breaking_changes' entry must "
                              f"name {table} and say why (as a dropped constraint does). Offending: {short}")
            continue
        if re.match(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\b", s, re.I):
            errors.append(f"schema_changes: a trigger reads `CREATE [OR REPLACE] TRIGGER name {{BEFORE|AFTER}} "
                          f"… ON table FOR EACH ROW EXECUTE FUNCTION fn()`. Offending: {short}")
            continue
        m = _DROP_TRIGGER_RE.match(s)
        if m:
            name, table = m.group(1).lower(), m.group(2).lower()
            later = any((t := _TRIGGER_RE.match(x)) and t.group(2).lower() == name and t.group(3).lower() == table
                        for x in stmts[i + 1:])
            if not later:
                errors.append(f"schema_changes: DROP TRIGGER IF EXISTS {name} ON {table} only as the step "
                              f"before a CREATE TRIGGER of the same name on the same table — dropping a "
                              f"trigger for good removes behaviour a delivered card may rely on, a person's "
                              f"decision. Offending: {short}")
            continue
        if re.match(r"^\s*DROP\s+TRIGGER\b", s, re.I):
            continue                       # without IF EXISTS: refused as not additive
        m = _INSERT_TARGET_RE.match(s)
        if m:
            table = m.group(1).lower()
            if table not in mine:
                errors.append(f"schema_changes: INSERT INTO {table} — a backfill may fill only a table this "
                              f"contract creates; adding rows to a delivered table changes data other cards "
                              f"read, a person's decision. Offending: {short}")
            elif not _ON_CONFLICT_NOTHING_RE.search(s):
                errors.append(f"schema_changes: a backfill must end with ON CONFLICT … DO NOTHING so it can "
                              f"run again on a database that already has the rows. Offending: {short}")
    return errors
_DROP_CONSTRAINT_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+[A-Za-z_]\w*\s+DROP\s+CONSTRAINT\b", re.IGNORECASE)
_ADD_CHECK_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+ADD\s+CONSTRAINT\s+([A-Za-z_]\w*)\s+CHECK\b", re.IGNORECASE)
_ADD_FK_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+ADD\s+CONSTRAINT\s+([A-Za-z_]\w*)\s+FOREIGN\s+KEY\b", re.IGNORECASE)
_ADD_COLUMN_RE = re.compile(
    r"ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_]\w*)",
    re.IGNORECASE)
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_]\w*)\s*\(([^;]*)\)",
    re.IGNORECASE | re.DOTALL)


def validate_schema_changes(stmts, breaking_changes=None) -> list:
    """Gate: every schema_changes statement must be ADDITIVE (ALTER..ADD COLUMN / CREATE TABLE /
    CREATE INDEX) or a constraint DROP. DROP COLUMN/RENAME/ALTER TYPE would break delivered cards
    sharing the table — those need a human decision, never an agent contract. Returns error strings.

    Dropping a CONSTRAINT is the one exception, and it is not a loophole: removing a constraint
    only widens what the table accepts, so no row that was legal becomes illegal and no delivered
    INSERT starts failing. It can still break a card that RELIED on the constraint, so it has to be
    justified in `breaking_changes` — which is what turns it from a silent widening into a stated
    decision. PLRS-106 is the case that found this: the pipeline had no path at all for
    'this constraint contradicts the design', and Prometheus invented a breaking_changes entry that
    nothing executed, so the deploy would have gone green with the 500 still live.
    """
    errors = []
    has_reason = bool(breaking_changes)
    for s in stmts or []:
        if not isinstance(s, str) or not s.strip():
            continue
        if not _ADDITIVE_RE.match(s):
            errors.append(
                f"schema_changes: NOT additive — only 'ALTER TABLE x ADD COLUMN ...', "
                f"'CREATE TABLE ...', 'CREATE INDEX ...', 'ALTER TABLE x DROP CONSTRAINT ...', "
                f"'ALTER TABLE x ADD CONSTRAINT c CHECK|FOREIGN KEY … NOT VALID', "
                f"'CREATE OR REPLACE FUNCTION …', 'CREATE [OR REPLACE] TRIGGER …', "
                f"'DROP TRIGGER IF EXISTS …' (before its CREATE) or 'INSERT INTO <a table this "
                f"contract creates> … ON CONFLICT DO NOTHING' are allowed "
                f"(DROP COLUMN/RENAME/retype/DELETE/UPDATE break already-delivered cards). "
                f"Offending: {s.strip()[:160]}")
        if _DROP_CONSTRAINT_RE.match(s):
            if "IF EXISTS" not in s.upper():
                errors.append(
                    f"schema_changes: DROP CONSTRAINT must use 'DROP CONSTRAINT IF EXISTS' so the "
                    f"deploy step is idempotent — the second deploy would otherwise crash on a "
                    f"constraint that is already gone. Offending: {s.strip()[:160]}")
            if not has_reason:
                errors.append(
                    f"schema_changes: dropping a constraint needs a matching 'breaking_changes' "
                    f"entry saying WHICH constraint goes and WHY. Removing one widens what the "
                    f"table accepts, so nothing fails loudly — a card that relied on it just "
                    f"starts passing data it used to reject, and no test anywhere notices. "
                    f"Offending: {s.strip()[:160]}")
        if _ADD_CHECK_RE.match(s) and not re.search(r"\bNOT\s+VALID\s*;?\s*$", s, re.IGNORECASE):
            errors.append(
                f"schema_changes: ADD CONSTRAINT … CHECK must end with NOT VALID — the live table "
                f"may already hold rows that break the rule (ONODE-12: the red team's own replays "
                f"left passes with txn_id ''), and validating them would crash the deploy. NOT "
                f"VALID checks every new write; cleaning the old rows and VALIDATE CONSTRAINT is a "
                f"runbook step. Offending: {s.strip()[:160]}")
        if _ADD_FK_RE.match(s) and not re.search(r"\bNOT\s+VALID\s*;?\s*$", s, re.IGNORECASE):
            errors.append(
                f"schema_changes: ADD CONSTRAINT … FOREIGN KEY must end with NOT VALID — the live "
                f"table may already hold rows whose key has no parent, and validating them would "
                f"crash the deploy. NOT VALID checks every new write; cleaning the old rows and "
                f"VALIDATE CONSTRAINT is a runbook step. Offending: {s.strip()[:160]}")
        if "ADD COLUMN" in s.upper() and "IF NOT EXISTS" not in s.upper():
            errors.append(
                f"schema_changes: ADD COLUMN must use 'ADD COLUMN IF NOT EXISTS' so the deploy "
                f"step is idempotent (re-deploys must not crash). Offending: {s.strip()[:160]}")
        if "ADD COLUMN" in s.upper() and "NOT NULL" in s.upper() and "DEFAULT" not in s.upper():
            errors.append(
                f"schema_changes: a NOT NULL column needs a DEFAULT — existing rows in the live "
                f"table cannot be backfilled by ALTER alone. Offending: {s.strip()[:160]}")
    errors += _procedural_problems(stmts, breaking_changes)
    return errors


def augment_schema(schema, stmts):
    """Fold declared schema_changes into a COPY of the live-schema dict, so static SQL checks
    treat the new columns/tables as existing (they will, once Hermes applies the ritual)."""
    if not schema or not stmts:
        return schema
    out = {k: (set(v) if isinstance(v, set) else v) for k, v in schema.items()}
    out["__required__"] = {k: set(v) for k, v in (schema.get("__required__") or {}).items()}
    for s in stmts:
        if not isinstance(s, str):
            continue
        m = _ADD_COLUMN_RE.search(s)
        if m:
            out.setdefault(m.group(1).lower(), set()).add(m.group(2).lower())
        m = _CREATE_TABLE_RE.search(s)
        if m:
            cols = {c.strip().split()[0].lower() for c in m.group(2).split(",")
                    if c.strip() and not c.strip().upper().startswith(("PRIMARY", "FOREIGN",
                                                                      "UNIQUE", "CHECK",
                                                                      "CONSTRAINT"))}
            out.setdefault(m.group(1).lower(), set()).update(cols)
    return out


def schema_changes_for(issue_key: str) -> list:
    """The declared schema_changes of `issue_key`'s saved design contract (empty when none) —
    lets Athena's CSV validator accept columns the ritual will create at deploy time."""
    # the contract lives in the dev repo (.olympus/contracts/); Athena (QA repo) and Hermes read
    # the KB copy, which apollo_client keeps honest against the project's git (contract_store)
    try:
        from core.tools.apollo_client import get_design_contract
        contract = get_design_contract(issue_key)
        return (contract or {}).get("schema_changes") or []
    except Exception:
        return []


def apply_schema_changes(issue_key: str, stmts, breaking_changes=None, uri: str = None) -> tuple:
    """Hermes deploy step: EXECUTE the contract's additive migrations against the live QA DB and
    COMMIT. Statements are idempotent by gate rule (IF NOT EXISTS), so re-deploys are safe.
    Returns (ok, report)."""
    stmts = [s for s in (stmts or []) if isinstance(s, str) and s.strip()]
    if not stmts:
        return True, "no schema_changes declared"
    errors = validate_schema_changes(stmts, breaking_changes)
    if errors:
        return False, "; ".join(errors)
    prefix = (issue_key or "").split("-")[0].upper()
    from core.config import env_value
    # `uri` = another environment's database (core/environments: the security / perf stacks)
    uri = uri or env_value(f"SCHEMA_DB_{prefix}")
    if not uri:
        return False, f"SCHEMA_DB_{prefix} not configured — cannot apply schema_changes"
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
        try:
            skipped = []
            with conn.cursor() as cur:
                for s in stmts:
                    # Postgres has no ADD CONSTRAINT IF NOT EXISTS: a re-deploy would crash on the
                    # constraint the first deploy added — so an existing one by name is skipped
                    m = _ADD_CHECK_RE.match(s)
                    if m:
                        cur.execute("SELECT 1 FROM pg_constraint WHERE conname = %s", (m.group(2),))
                        if cur.fetchone():
                            skipped.append(m.group(2))
                            continue
                    # nor a plain CREATE TRIGGER (OLY-54): the trigger the first deploy made is kept
                    t = _TRIGGER_RE.match(s)
                    if t and not t.group(1):
                        cur.execute("SELECT 1 FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid "
                                    "WHERE g.tgname = %s AND c.relname = %s",
                                    (t.group(2).lower(), t.group(3).lower()))
                        if cur.fetchone():
                            skipped.append(t.group(2))
                            continue
                    cur.execute(s)
            conn.commit()
            return True, f"applied {len(stmts) - len(skipped)} schema change(s): " + " | ".join(
                s.strip()[:80] for s in stmts) + (f" (already present: {', '.join(skipped)})" if skipped else "")
        finally:
            conn.close()
    except Exception as e:
        msg = str(e).splitlines()[0][:300]
        hint = _unique_violation_hint(stmts, msg, uri)
        return False, f"schema_changes failed on live QA DB: {msg}{hint}"


_UNIQUE_TARGET_RE = re.compile(r"CREATE\s+UNIQUE\s+INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)\s+ON\s+(\w+)\s*\(\s*(\w+)\s*\)", re.I)


def unique_target(stmt: str):
    """(index, table, column) of a single-column CREATE UNIQUE INDEX, else None."""
    m = _UNIQUE_TARGET_RE.search(stmt or "")
    return (m.group(1), m.group(2), m.group(3)) if m else None


def _unique_violation_hint(stmts, msg: str, uri: str) -> str:
    """When a UNIQUE index cannot be created, say WHICH values are duplicated (and how many rows
    each) — ONODE-23 (6 Nov 2026): 'could not create unique index "passes_txn_id_unique"' said
    nothing, and the four offending rows were Hermes's own smoke passes. Best-effort: any failure
    to look adds nothing."""
    if "could not create unique index" not in msg.lower():
        return ""
    idx = msg.split('"')[1] if msg.count('"') >= 2 else ""
    target = next((t for t in (unique_target(s) for s in stmts) if t and (not idx or t[0] == idx)), None)
    if not target:
        return ""
    _, table, col = target
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT {col}, count(*) FROM {table} WHERE {col} IS NOT NULL "
                            f"GROUP BY {col} HAVING count(*) > 1 ORDER BY 2 DESC LIMIT 5")
                rows = cur.fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return ""
    if not rows:
        return ""
    dup = ", ".join(f"{col}={v!r} ×{n}" for v, n in rows)
    return (f" — duplicates on {table}: {dup}. A unique index needs the data clean first: "
            f"quarantine or delete the duplicates (a smoke_txn* value is a leftover of Hermes's own "
            f"smoke test — delete it), then re-run the deploy.")


# --- ORM ↔ live DB verification (closes the ritual's REVERSE direction, SCRUM-55) --------------
# The ritual above covers contract→DB: declared schema_changes get applied at deploy. But
# "Hephaestus mirrors the column in models.py" was only a convention — a column added in models.py
# that the contract never declared gets NO ALTER (create_all skips existing tables), the app boots
# green, and the card dies at runtime on its first query. This check runs AFTER apply_schema_changes
# (so the live DB is post-ritual) and fails the deploy while the fix is still one contract edit away.

_TABLENAME_RE = re.compile(r"__tablename__\s*=\s*[\"']([A-Za-z_]\w*)[\"']")
_ORM_COLUMN_RE = re.compile(
    r"^\s*([A-Za-z_]\w*)\s*(?::[^=]+)?=\s*(?:sa\.|sqlalchemy\.)?Column\(\s*"
    r"(?:[\"']([A-Za-z_]\w*)[\"']\s*,\s*)?"       # optional explicit column-name first arg
    r"([A-Za-z_]\w*(?:\([^)]*\))?)?",              # first type token, e.g. Integer / Numeric(10,2)
    re.MULTILINE)
# ORM type token → a Postgres type usable in the suggested ALTER (best-effort; unknown → TEXT)
_ORM_TO_PG = {"integer": "INTEGER", "biginteger": "BIGINT", "smallinteger": "SMALLINT",
              "string": "VARCHAR", "text": "TEXT", "boolean": "BOOLEAN", "float": "DOUBLE PRECISION",
              "datetime": "TIMESTAMP", "date": "DATE", "time": "TIME", "numeric": "NUMERIC",
              "json": "JSONB", "largebinary": "BYTEA"}


def orm_columns_from_source(source: str) -> dict:
    """Parse SQLAlchemy declarative models from source text → {table: {column: pg_type}}.

    Regex-based on purpose: importing the target repo's models would execute its code inside
    Olympus's process (wrong deps, wrong side effects). The declarative style is line-regular
    enough — the same bet check_sql already makes on SQL text."""
    tables = {}
    current = None
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if re.match(r"class\s+\w+", stripped):
            current = None  # a new class without __tablename__ yet owns no columns
        m = _TABLENAME_RE.search(stripped)
        if m:
            current = m.group(1).lower()
            tables.setdefault(current, {})
            continue
        if current is None:
            continue
        m = _ORM_COLUMN_RE.match(line)
        if m:
            attr, explicit, type_tok = m.group(1), m.group(2), (m.group(3) or "")
            col = (explicit or attr).lower()
            base = type_tok.split("(")[0].lower()
            pg = _ORM_TO_PG.get(base, "TEXT")
            if base == "numeric" and "(" in type_tok:
                pg = "NUMERIC(" + type_tok.split("(", 1)[1]
            if base == "string" and "(" in type_tok:
                pg = "VARCHAR(" + type_tok.split("(", 1)[1]
            tables[current][col] = pg
    return {t: cols for t, cols in tables.items() if cols}


def _find_model_files(workspace: str) -> list:
    """models.py files in the deploy workspace, skipping virtualenv/vendor trees."""
    import os
    hits = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in (".git", ".venv", "venv", "node_modules",
                                                "__pycache__", "site-packages")]
        for f in files:
            if f == "models.py":
                hits.append(os.path.join(root, f))
    return hits


def verify_orm_columns(issue_key: str, workspace: str) -> tuple:
    """Deploy gate: every column the merged code's ORM expects must EXIST in the live QA DB.

    Run after apply_schema_changes — the DB is post-ritual, so anything still missing means the
    code added a column the contract never declared (create_all will not ALTER it in). Fails with
    the exact schema_changes statement to add, so the fix is a copy-paste, not a diagnosis.
    Fail-open like the rest of this module: no DB / no models.py = skipped, never a block."""
    live = load_live_schema(issue_key)
    if not live:
        return True, "ORM check skipped — SCHEMA_DB not configured or unreachable"
    files = _find_model_files(workspace)
    if not files:
        return True, "ORM check skipped — no models.py in the deploy workspace"
    orm = {}
    for path in files:
        try:
            with open(path, encoding="utf-8") as f:
                parsed = orm_columns_from_source(f.read())
            for t, cols in parsed.items():
                orm.setdefault(t, {}).update(cols)
        except Exception as e:
            return True, f"ORM check skipped — cannot parse {path}: {e}"
    if not orm:
        return True, "ORM check skipped — no declarative tables parsed"

    errors, notes = [], []
    for table, cols in sorted(orm.items()):
        if table not in live:
            # the app's own create_all makes brand-new tables at boot — existence is its job
            notes.append(f"table '{table}' not in live DB (new table — create_all creates it)")
            continue
        missing = sorted(set(cols) - live[table])
        for col in missing:
            errors.append(
                f"models.py expects '{table}.{col}' but the live QA DB does not have it and the "
                f"contract's schema_changes never adds it — create_all does NOT alter existing "
                f"tables, so the app boots green and dies on the first query that touches it. "
                f"Add to the contract's schema_changes: "
                f"\"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {cols[col]};\"")

    # reverse drift is a warning, not a block: the DB has the column (ritual applied it) but the
    # merged code never mirrored it — behaviour gates (smoke/robot) own that failure mode.
    for s in schema_changes_for(issue_key):
        m = _ADD_COLUMN_RE.search(s or "")
        if m and m.group(1).lower() in orm and m.group(2).lower() not in orm[m.group(1).lower()]:
            notes.append(f"contract adds '{m.group(1).lower()}.{m.group(2).lower()}' but models.py "
                         f"does not mirror it — fresh create_all DBs (dev/tests) will lack it")

    if errors:
        return False, "\n".join(errors + notes)
    detail = f"{sum(len(c) for c in orm.values())} ORM column(s) across {len(orm)} table(s) all exist in the live QA DB"
    if notes:
        detail += " | " + " | ".join(notes)
    return True, detail



# --- code SQL ↔ live DB: the reverse direction for code that has no ORM --------------------------
# verify_orm_columns reads SQLAlchemy models.py and nothing else. A repo that talks to the database
# in SQL text (ONODE: `pool.query("SELECT … FROM passes WHERE …")` in TypeScript) was answered
# "ORM check skipped — no models.py in the deploy workspace" on every deploy since 2 Nov 2026, so a
# column the merged code reads or writes that neither the app's boot nor the contract's
# schema_changes created would have deployed green and died on the first query. The SQL the code
# will send is in the source; it is checked the way the contract's own SQL is (check_sql), against
# the database as it stands after the deploy and the ritual.
_CODE_EXTS = (".ts", ".tsx", ".js", ".mjs", ".cjs", ".py", ".go", ".java", ".kt", ".rb", ".cs", ".php")
_CODE_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "dist", "build", "out", "coverage", "__pycache__",
                   "tests", "test", "__tests__", "e2e", "migrations", ".olympus", "tmp", "results"}
_CODE_TEST_FILE = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?$|^test_.*\.py$|_test\.(py|go)$)", re.IGNORECASE)
# a string literal that IS a statement: starts with the verb (after whitespace)
_SQL_LITERAL = re.compile(r"(`|\"\"\"|\'\'\'|\"|\')\s*((?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b[\s\S]*?)\1",
                          re.IGNORECASE)
_SEL_COLS = re.compile(r"^\s*SELECT\s+(?:DISTINCT\s+)?(.*?)\s+FROM\s+([A-Za-z_]\w*)\b", re.IGNORECASE | re.DOTALL)
_RETURNING = re.compile(r"\bRETURNING\s+(.*?)\s*$", re.IGNORECASE | re.DOTALL)
_UPDATE = re.compile(r"^\s*UPDATE\s+([A-Za-z_]\w*)\s+SET\s+(.*?)(?:\s+WHERE\b|\s+RETURNING\b|$)", re.IGNORECASE | re.DOTALL)
_INTO = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", re.IGNORECASE)
_DELETE = re.compile(r"^\s*DELETE\s+FROM\s+([A-Za-z_]\w*)\b", re.IGNORECASE)
_PLAIN_COL = re.compile(r"^[A-Za-z_]\w*$")
_MULTI_TABLE = re.compile(r"\bJOIN\b|\bFROM\s+[A-Za-z_]\w*\s*,|\bUSING\b|\bWITH\b", re.IGNORECASE)


def code_sql_statements(workspace: str) -> list:
    """[(relative path, line, statement)] — every SQL statement written as a string literal in
    the repo's non-test source. A statement whose table or columns are built at run time
    (`${table}`, `%s` for an identifier, f-string braces) is left out: there is nothing to read."""
    import os
    out = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in _CODE_SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if not name.lower().endswith(_CODE_EXTS) or _CODE_TEST_FILE.search(name):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            for m in _SQL_LITERAL.finditer(text):
                stmt = " ".join(m.group(2).split())
                if "${" in stmt or re.search(r"\{[A-Za-z_]", stmt):
                    continue
                out.append((os.path.relpath(path, workspace).replace("\\", "/"),
                            text.count("\n", 0, m.start()) + 1, stmt))
    return out


def _plain_columns(cell: str) -> list:
    """The bare column names of a comma list — `id, txn_id` → both; `count(*)`, `a AS b`, `t.x`,
    `*`, `$1` and anything else that is not a bare name is not a column this can judge."""
    return [c.strip().strip('"').lower() for c in (cell or "").split(",") if _PLAIN_COL.match(c.strip().strip('"'))]


def code_sql_gaps(stmt: str, schema: dict) -> list:
    """What one statement asks of the schema that the schema does not have: [(table, column|None)]."""
    gaps = []
    if _MULTI_TABLE.search(stmt):
        return gaps                              # more than one table: a column's owner is not readable here

    def need(table, cols):
        table = table.lower()
        if table not in schema:
            gaps.append((table, None))
            return
        gaps.extend((table, c) for c in cols if c not in schema[table])

    m = _INTO.match(stmt)
    if m:
        need(m.group(1), _plain_columns(m.group(2)))
        table = m.group(1)
    else:
        m = _UPDATE.match(stmt)
        if m:
            need(m.group(1), [c for c in (a.split("=")[0].strip().strip('"').lower() for a in m.group(2).split(","))
                              if _PLAIN_COL.match(c)])
            table = m.group(1)
        else:
            m = _SEL_COLS.match(stmt)
            if m:
                need(m.group(2), _plain_columns(m.group(1)))
                table = m.group(2)
            else:
                m = _DELETE.match(stmt) or re.match(r"^\s*INSERT\s+INTO\s+([A-Za-z_]\w*)", stmt, re.IGNORECASE)
                if not m:
                    return gaps
                need(m.group(1), [])             # `INSERT INTO t SELECT …`: the table, nothing more
                if not _DELETE.match(stmt):
                    return gaps
                table = m.group(1)
    table = table.lower()
    if table in schema:
        r = _RETURNING.search(stmt)
        if r:
            gaps.extend((table, c) for c in _plain_columns(r.group(1)) if c not in schema[table])
        outer, _subs = _split_subqueries(stmt)
        for wm in _WHERE_COL_RE.finditer(outer):
            if wm.group(1).lower() not in schema[table] and wm.group(1).upper() not in ("NOT", "EXISTS"):
                gaps.append((table, wm.group(1).lower()))
    return list(dict.fromkeys(gaps))


def verify_code_sql(issue_key: str, workspace: str) -> tuple:
    """Deploy gate: every table and column the merged code's SQL names must EXIST in the live QA DB.

    Run after the stack is up (the app's own boot DDL has run) and after apply_schema_changes — so
    what is still missing is something the code expects and nothing creates. Fail-open like the
    rest of this module: no database, no SQL in the source = skipped, never a block."""
    live = load_live_schema(issue_key)
    if not live:
        return True, "code SQL check skipped — SCHEMA_DB not configured or unreachable"
    try:
        found = code_sql_statements(workspace)
    except Exception as e:  # noqa: BLE001
        return True, f"code SQL check skipped — could not read the source: {e}"
    if not found:
        return True, "code SQL check skipped — no SQL statement written in the source"
    problems, files = [], set()
    for rel, line, stmt in found:
        files.add(rel)
        for table, col in code_sql_gaps(stmt, live):
            if col is None:
                problems.append(f"  - {rel}:{line} uses table '{table}', which the live QA DB does not have "
                                f"(tables: {sorted(t for t in live if t != '__required__')})")
            else:
                problems.append(f"  - {rel}:{line} uses {table}.{col}, which the live QA DB does not have "
                                f"({table}: {sorted(live[table])})")
    if problems:
        problems = list(dict.fromkeys(problems))
        return False, (f"{len(problems)} place(s) in the merged code name schema the live QA DB does not have:\n"
                       + "\n".join(problems[:20]))
    return True, f"{len(found)} SQL statement(s) in {len(files)} source file(s) match the live schema"


def check_sql(statements, label: str, schema) -> list:
    """Validate SQL text against `schema`. Returns error strings that NAME the real schema, so the
    model can rewrite its own SQL on the retry (the feedback is the point, not just the rejection)."""
    if not schema or not statements:
        return []
    if isinstance(statements, str):
        statements = [statements]

    required = schema.get("__required__", {})
    real_tables = sorted(t for t in schema if t != "__required__")
    errors = []
    for raw in statements:
        if not isinstance(raw, str):
            continue
        for stmt in _SPLIT_RE.split(raw):
            if not stmt or not stmt.strip():
                continue
            # เคยหลุด PLRS-14: seed start_time='2023-10-05T14:48:00Z' → smoke/เทสรันทีหลังตกนอก
            # time window เสมอ (happy path 409 ตลอดกาล)
            if _ABS_TS_RE.search(stmt):
                errors.append(
                    f"{label}: contains an ABSOLUTE timestamp — tests and the deploy smoke run at "
                    f"an unknowable wall-clock time, so a fixed date is already outside any time "
                    f"window when they run. Seed time columns RELATIVE to execution time: "
                    f"NOW() +/- INTERVAL, e.g. NOW() + INTERVAL '30 minutes'.")
            m = _INSERT_RE.search(stmt)
            if m:
                table = m.group(1).lower()
                cols = [c.strip().strip('"').lower() for c in m.group(2).split(",") if c.strip()]
                if table not in schema:
                    errors.append(
                        f"{label}: table '{table}' does NOT exist in the project database. Real "
                        f"tables: {real_tables}. Use the EXISTING entity's table — a follow-on "
                        f"story never invents a new one.")
                else:
                    unknown = [c for c in cols if c not in schema[table]]
                    if unknown:
                        errors.append(
                            f"{label}: table '{table}' has no column(s) {unknown}. Its real columns: "
                            f"{sorted(schema[table])}. A derived state (e.g. 'expired') is computed "
                            f"from real columns, never stored as one.")
                    missing = sorted(required.get(table, set()) - set(cols))
                    if missing:
                        errors.append(
                            f"{label}: INSERT INTO {table} omits NOT-NULL column(s) {missing} — the "
                            f"row dies with a NotNullViolation at run time. Include them in the "
                            f"INSERT (client-side defaults do not exist at the SQL level).")
                continue
            # Each sub-SELECT answers to its own FROM table, so it is checked as a statement in
            # its own right and the outer clause is checked without it.
            outer, subqueries = _split_subqueries(stmt)
            for part in [outer] + subqueries:
                m = _TABLE_RE.search(part)
                if not m:
                    continue
                table = m.group(1).lower()
                if table not in schema:
                    errors.append(
                        f"{label}: table '{table}' does NOT exist in the project database. Real "
                        f"tables: {real_tables}.")
                    continue
                # WHERE-column check (PLRS-20: SELECT/DELETE ... WHERE session_id = ... on a
                # table whose column is reservation_id — เคยรอดเพราะเช็คแค่ชื่อตาราง)
                for wm in _WHERE_COL_RE.finditer(part):
                    wcol = wm.group(1).lower()
                    if wcol not in schema[table]:
                        errors.append(
                            f"{label}: '{table}' has no column '{wcol}' (used in WHERE). Its "
                            f"real columns: {sorted(schema[table])}.")
    return errors
