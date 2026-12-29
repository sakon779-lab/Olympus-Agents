"""A project's schema lives in ONE place, as versioned changes its repo carries (16 Nov 2026).

The user's design, asked for again that day: SQL kept per version next to the code, so a database
can be told which version it is at, taken back when a release goes wrong, and built at an OLDER
version to test against. What Olympus had was a ritual without a ledger — a contract declares
`schema_changes`, Hermes executes them on the QA database, and every extra environment gets the
whole history replayed (core/environments). Nothing recorded what a database had received, and
nothing could undo it. ONODE's schema came from three places that day: `ensureSchema()` at the
app's boot, a `migrations/` folder nothing ran, and the contracts.

The tool is the project's choice, declared like its stack and its CI:

    .olympus/project.json
      "migrations": {"tool": "liquibase", "changelog": "db/changelog/master.yaml"}

Liquibase (5.x, the user's pick) keeps a `DATABASECHANGELOG` table in each database — the ledger —
and reads the changes from the repo:

    db/changelog/master.yaml            includes one file per card, each followed by a tag = the card's key
    db/changelog/cards/<KEY>.sql        formatted SQL: one changeset per statement, each with its --rollback

Three things the trial of that day settled (scratch database, Liquibase 5.0.1):
  * a tag set with the `tag` COMMAND lives only in that database; a fresh database knows the tags
    the CHANGELOG carries — so the tag is a changeset in master.yaml, after each card's include;
  * 5.0 ships no JDBC driver — the image is built once with `lpm add postgresql`
    (`olympus-liquibase:5.0-pg`, `python -m tools.db_version --build-image`);
  * a changeset that may meet a database which already has its object (the baseline: tables an
    app's boot created) carries a precondition with onFail:MARK_RAN, so ONE changelog serves an
    empty database and a half-built one.

A card's file is GENERATED from its contract (`schema_changes` + `schema_rollback`, statement for
statement) when the contract is published — no model writes it, so it cannot drift from the
design; the deploy refuses a file that no longer says what the contract says.
"""
import json
import logging
import os
import re
import subprocess
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

logger = logging.getLogger("Migrations")

TOOLS = ("liquibase",)
DEFAULT_IMAGE = "olympus-liquibase:5.0-pg"
DEFAULT_CHANGELOG = "db/changelog/master.yaml"
AUTHOR = "olympus"
TIMEOUT_S = int(os.getenv("MIGRATIONS_TIMEOUT_S", "180"))


# ───────────────────────────────────────────────────────────────────────── the declaration
def declared(issue_key: str) -> Optional[Dict]:
    """The card's project `migrations` declaration, normalised — None when the project declares
    none (the contract's schema_changes are then executed directly, as before). An unknown tool
    is loud: a typo must not silently fall back to the old path."""
    try:
        from core.roles import declared_project
        raw = (declared_project(issue_key) or {}).get("migrations")
    except Exception:  # noqa: BLE001
        raw = None
    return normalise(raw)


def normalise(raw) -> Optional[Dict]:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError('.olympus/project.json "migrations" must be an object: {"tool": "liquibase", …}')
    tool = str(raw.get("tool") or "").strip().lower()
    if tool not in TOOLS:
        raise ValueError(f'.olympus/project.json "migrations.tool" is {raw.get("tool")!r} — known: {list(TOOLS)}')
    changelog = str(raw.get("changelog") or DEFAULT_CHANGELOG).strip().replace("\\", "/").lstrip("/")
    return {"tool": tool, "changelog": changelog,
            "image": str(raw.get("image") or os.getenv("MIGRATIONS_IMAGE") or DEFAULT_IMAGE).strip()}


def changelog_dir(cfg: Dict) -> str:
    return os.path.dirname(cfg["changelog"]) or "."


def card_rel(cfg: Dict, key: str) -> str:
    """The repo path of a card's own changes."""
    return f"{changelog_dir(cfg)}/cards/{key.strip().upper()}.sql"


# ───────────────────────────────────────────────────────────────────── contract → changeset
_ADD_CONSTRAINT = re.compile(r"^\s*ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+ADD\s+CONSTRAINT\s+([A-Za-z_]\w*)\b", re.I)
_DROP_CONSTRAINT = re.compile(r"^\s*ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+DROP\s+CONSTRAINT\s+(?!IF\s+EXISTS)([A-Za-z_]\w*)\b", re.I)
_CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\s+(?!IF\s+NOT\s+EXISTS)([A-Za-z_]\w*)\b", re.I)
_CREATE_INDEX = re.compile(r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!IF\s+NOT\s+EXISTS)([A-Za-z_]\w*)\b", re.I)
_ADD_COLUMN = re.compile(r"^\s*ALTER\s+TABLE\s+([A-Za-z_]\w*)\s+ADD\s+COLUMN\s+(?!IF\s+NOT\s+EXISTS)([A-Za-z_]\w*)\b", re.I)
# OLY-54: a plain CREATE TRIGGER (CREATE OR REPLACE needs nothing) and a dollar-quoted body
_CREATE_TRIGGER = re.compile(r"^\s*CREATE\s+TRIGGER\s+([A-Za-z_]\w*)\s+.*?\bON\s+([A-Za-z_]\w*)\b", re.I | re.S)
_DOLLAR_QUOTE = re.compile(r"\$[A-Za-z_]*\$")


def precondition(stmt: str) -> str:
    """The `--precondition-sql-check` line for a statement that is not idempotent by itself, ""
    when it is (IF NOT EXISTS / IF EXISTS forms need none). Postgres has no ADD CONSTRAINT IF NOT
    EXISTS, so a constraint is the usual case; the others cover a hand-written baseline."""
    m = _ADD_CONSTRAINT.match(stmt)
    if m:
        return f"expectedResult:0 SELECT count(*) FROM pg_constraint WHERE conname = '{m.group(2).lower()}'"
    m = _DROP_CONSTRAINT.match(stmt)
    if m:
        return f"expectedResult:1 SELECT count(*) FROM pg_constraint WHERE conname = '{m.group(2).lower()}'"
    m = _CREATE_TABLE.match(stmt)
    if m:
        return ("expectedResult:0 SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' "
                f"AND table_name = '{m.group(1).lower()}'")
    m = _CREATE_INDEX.match(stmt)
    if m:
        return f"expectedResult:0 SELECT count(*) FROM pg_indexes WHERE schemaname = 'public' AND indexname = '{m.group(1).lower()}'"
    m = _ADD_COLUMN.match(stmt)
    if m:
        return ("expectedResult:0 SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
                f"AND table_name = '{m.group(1).lower()}' AND column_name = '{m.group(2).lower()}'")
    m = _CREATE_TRIGGER.match(stmt)
    if m:
        return ("expectedResult:0 SELECT count(*) FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid "
                f"WHERE g.tgname = '{m.group(1).lower()}' AND c.relname = '{m.group(2).lower()}'")
    return ""


def _stmt(s) -> str:
    return " ".join(str(s or "").split()).rstrip(";").strip()


def statements(contract: Optional[dict]) -> Tuple[List[str], List[str]]:
    """(schema_changes, schema_rollback) of a contract as clean one-line statements."""
    c = contract or {}
    return ([_stmt(s) for s in (c.get("schema_changes") or []) if _stmt(s)],
            [_stmt(s) for s in (c.get("schema_rollback") or []) if _stmt(s)])


_UNDO_SHAPE = re.compile(
    r"^\s*(?:DROP\s+(?:TABLE|INDEX|SEQUENCE|VIEW|FUNCTION|TRIGGER)\b"
    r"|ALTER\s+TABLE\s+[A-Za-z_]\w*\s+DROP\s+(?:COLUMN|CONSTRAINT)\b"
    r"|ALTER\s+TABLE\s+[A-Za-z_]\w*\s+ADD\s+CONSTRAINT\b)", re.I)   # ADD CONSTRAINT undoes a DROP CONSTRAINT


EMPTY_UNDO = "empty"           # Liquibase's own word for a changeset with nothing to undo


def rollback_problems(contract: Optional[dict]) -> List[str]:
    """Why a contract's schema cannot be versioned as it stands — [] when it can.

    `schema_rollback[i]` undoes `schema_changes[i]`: same length, in the same order (the changeset
    file is written pair by pair, and Liquibase runs the undo of the LAST change first)."""
    changes, undo = statements(contract)
    if not changes:
        return ([] if not undo else
                ["schema_rollback is declared but schema_changes is empty — an undo needs the change it undoes."])
    if not undo:
        return [f"schema_changes declares {len(changes)} statement(s) and schema_rollback none. This project "
                f"versions its database (.olympus/project.json \"migrations\"): every change carries the "
                f"statement that undoes it, so a release can be taken back and an older version can be built. "
                f"Add \"schema_rollback\": one statement per schema_changes entry, in the same order — e.g. "
                f"ADD COLUMN x → \"ALTER TABLE t DROP COLUMN IF EXISTS x\"; CREATE TABLE t → \"DROP TABLE IF "
                f"EXISTS t\"; CREATE INDEX i → \"DROP INDEX IF EXISTS i\"; ADD CONSTRAINT c → \"ALTER TABLE t "
                f"DROP CONSTRAINT IF EXISTS c\"; DROP CONSTRAINT c → the ADD CONSTRAINT that restores it."]
    problems = []
    if len(undo) != len(changes):
        problems.append(f"schema_rollback has {len(undo)} statement(s) for {len(changes)} schema_changes — one "
                        f"undo per change, in the same order (rollback[i] undoes changes[i]).")
    from core.schema_gate import created_tables
    mine = created_tables(changes)
    for i, u in enumerate(undo):
        if u.lower() == EMPTY_UNDO:
            # OLY-54: two changes have nothing of their own to undo — the DROP TRIGGER IF EXISTS before
            # a CREATE TRIGGER (that CREATE's undo drops it), and a backfill of a table this contract
            # creates (that table's undo drops its rows). Anything else declared `empty` loses data.
            ch = changes[i] if i < len(changes) else ""
            prelude = re.match(r"^\s*DROP\s+TRIGGER\s+IF\s+EXISTS\b", ch, re.I)
            fill = re.match(r"^\s*INSERT\s+INTO\s+([A-Za-z_]\w*)", ch, re.I)
            if not (prelude or (fill and fill.group(1).lower() in mine)):
                problems.append(f"schema_rollback[{i}] is `empty`, which only a DROP TRIGGER IF EXISTS before its "
                                f"CREATE, or a backfill of a table this contract creates, may be — `{ch[:100]}` "
                                f"needs a statement that undoes it.")
            continue
        if not _UNDO_SHAPE.match(u):
            problems.append(f"schema_rollback[{i}] is not an undo: `{u[:100]}`. An undo DROPs what its change "
                            f"added (table / column / index / constraint / function / trigger) or ADDs back the "
                            f"constraint it dropped; a backfill of a table this contract creates, or the DROP "
                            f"TRIGGER IF EXISTS before a CREATE TRIGGER, has the undo `{EMPTY_UNDO}`.")
        elif i < len(changes) and _stmt(u).lower() == _stmt(changes[i]).lower():
            problems.append(f"schema_rollback[{i}] repeats its own change — it must undo it.")
    return problems


def changeset_sql(key: str, contract: Optional[dict]) -> str:
    """The card's changes as a Liquibase formatted-SQL file — "" when the contract changes no
    schema. Deterministic: the same contract always gives the same bytes (Liquibase checksums
    every applied changeset, so a file that changed after it ran is refused by the tool itself)."""
    key = key.strip().upper()
    changes, undo = statements(contract)
    if not changes:
        return ""
    out = ["--liquibase formatted sql",
           f"-- {key}: generated from the design contract's schema_changes / schema_rollback",
           "-- (core/migrations.py). Do not edit: change the contract; a new card adds a new file.", ""]
    for i, s in enumerate(changes, 1):
        # a dollar-quoted body holds its own `;` — Liquibase must not split it (OLY-54)
        out.append(f"--changeset {AUTHOR}:{key}-{i}" + (" splitStatements:false" if _DOLLAR_QUOTE.search(s) else ""))
        pre = precondition(s)
        if pre:
            out += ["--preconditions onFail:MARK_RAN onError:HALT", f"--precondition-sql-check {pre}"]
        out.append(s + ";")
        u = undo[i - 1] if i - 1 < len(undo) else EMPTY_UNDO
        out.append("--rollback empty" if u.lower() == EMPTY_UNDO else f"--rollback {u};")
        out.append("")
    return "\n".join(out)


_BASELINE_RE = re.compile(r"^--[^\n]*\bBASELINE\b", re.M)


def is_baseline(text: str) -> bool:
    """A card file a person wrote from the schema a database ALREADY had (its header says
    BASELINE) — the history before the project was versioned. It is not generated from the card's
    contract (that contract predates `schema_rollback`), so it is never compared with one, never
    rewritten, and a revision of that card is not asked to restate its schema."""
    return bool(_BASELINE_RE.search("\n".join(str(text or "").splitlines()[:8])))


_INCLUDE_RE = re.compile(r"cards/([A-Za-z][A-Za-z0-9]*-\d+)\.sql")


def master_keys(master_text: str) -> List[str]:
    """The cards a master changelog includes, in order."""
    return [m.group(1).upper() for m in _INCLUDE_RE.finditer(master_text or "")]


def master_with(master_text: str, key: str) -> str:
    """`master_text` with the card's include and its tag appended — unchanged when it is there.
    Order is history: a card is only ever added at the end."""
    key = key.strip().upper()
    text = (master_text or "").rstrip("\n")
    if not text.strip():
        text = "databaseChangeLog:"
    if key in master_keys(text):
        return text + "\n"
    return (text + f"\n  - include: {{file: cards/{key}.sql, relativeToChangelogFile: true}}"
                   f"\n  - changeSet: {{id: tag-{key}, author: {AUTHOR}, changes: [{{tagDatabase: {{tag: {key}}}}}]}}\n")


def write_card(repo_dir: str, key: str, contract: Optional[dict], cfg: Optional[Dict]) -> List[str]:
    """Write the card's changeset file and add it to the master changelog in `repo_dir` (a
    checkout on the card's branch). Returns the repo-relative paths written — [] when the project
    declares no migrations or the contract changes no schema."""
    if not cfg:
        return []
    sql = changeset_sql(key, contract)
    if not sql:
        return []
    rel_card, rel_master = card_rel(cfg, key), cfg["changelog"]
    written = []
    for rel, text in ((rel_card, sql),):
        path = os.path.join(repo_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = open(path, encoding="utf-8").read() if os.path.isfile(path) else None
        if old is not None and is_baseline(old):
            continue                     # the baseline is history: it has run, and it stays as written
        if old != text:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            written.append(rel)
    mpath = os.path.join(repo_dir, rel_master)
    old = open(mpath, encoding="utf-8").read() if os.path.isfile(mpath) else ""
    new = master_with(old, key)
    if new != old:
        os.makedirs(os.path.dirname(mpath), exist_ok=True)
        with open(mpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        written.append(rel_master)
    return written


def file_problems(repo_dir: str, key: str, contract: Optional[dict], cfg: Optional[Dict]) -> List[str]:
    """Does the checkout's changelog say what the contract says? [] when it does (or nothing is
    declared / changed). The deploy asks this before it runs anything."""
    if not cfg:
        return []
    want = changeset_sql(key, contract)
    if not want:
        return []
    key = key.strip().upper()
    rel_card, rel_master = card_rel(cfg, key), cfg["changelog"]
    path = os.path.join(repo_dir, rel_card)
    if not os.path.isfile(path):
        return [f"{rel_card} is missing — the contract of {key} declares schema_changes and the project versions "
                f"its database, but the card's changeset file is not in the deployed code."]
    have = open(path, encoding="utf-8").read().replace("\r\n", "\n")
    problems = []
    if not is_baseline(have) and have.strip() != want.strip():
        problems.append(f"{rel_card} does not say what the contract of {key} says (it was edited by hand, or the "
                        f"contract was revised after the file was written). The file is generated from "
                        f"schema_changes / schema_rollback — regenerate it: python -m tools.db_version {key} --write")
    mpath = os.path.join(repo_dir, rel_master)
    master = open(mpath, encoding="utf-8").read() if os.path.isfile(mpath) else ""
    if key not in master_keys(master):
        problems.append(f"{rel_master} does not include cards/{key}.sql — the change would never run.")
    elif f"tag: {key}" not in master.replace('"', "").replace("'", ""):
        problems.append(f"{rel_master} includes cards/{key}.sql but carries no tag {key} after it — a database "
                        f"could not be built at, or taken back to, this card.")
    return problems


def delivered_card_text(workspace: str, cfg: Optional[Dict], key: str, base: str = "main") -> str:
    """The card's changeset file as origin/<base> of `workspace` holds it — "" when it is not
    there (or git cannot say). Read through git: no checkout is touched."""
    if not cfg:
        return ""
    try:
        r = subprocess.run(["git", "show", f"origin/{base}:{card_rel(cfg, key)}"], cwd=workspace,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           env=dict(os.environ, MSYS_NO_PATHCONV="1"))
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.replace("\r\n", "\n") if r.returncode == 0 else ""


def delivered_sql(workspace: str, cfg: Optional[Dict], base: str = "main") -> List[str]:
    """Every .sql file under the changelog's folder as origin/<base> holds it — the schema that
    ships. [] when the project declares no migrations or git cannot say. No checkout is touched."""
    if not cfg or not workspace or not os.path.isdir(os.path.join(workspace, ".git")):
        return []
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    try:
        ls = subprocess.run(["git", "ls-tree", "-r", "--name-only", f"origin/{base}", "--", changelog_dir(cfg)],
                            cwd=workspace, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=30, env=env)
        texts = []
        for rel in (ls.stdout.splitlines() if ls.returncode == 0 else []):
            if rel.lower().endswith(".sql"):
                r = subprocess.run(["git", "show", f"origin/{base}:{rel}"], cwd=workspace, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=30, env=env)
                if r.returncode == 0:
                    texts.append(r.stdout)
        return texts
    except (OSError, subprocess.SubprocessError):
        return []


def check_vocabulary(issue_key: str, workspace: str = "") -> set:
    """Values a CHECK (<column> IN (…)) of the card's project's delivered schema allows — what an
    oracle may write into that column without "looking it up" (rules_sandbox.lookup_table_oracle).
    Empty when the project declares no migrations or no clone can be read: the gate is then as
    strict as before, never looser."""
    from core.rules_sandbox import check_vocabulary as _vocab
    try:
        cfg = declared(issue_key)
    except ValueError:
        return set()
    if not cfg:
        return set()
    if not workspace:
        try:
            from core.contract_store import writer_workspace
            workspace = writer_workspace(issue_key)
        except Exception:  # noqa: BLE001
            return set()
    return _vocab(delivered_sql(workspace, cfg))


def applied_in(key: str, uris) -> Optional[bool]:
    """Has any of these databases run a changeset of this card? True / False, or None when one of
    them cannot be read (unknown is never "no")."""
    key = key.strip().upper()
    try:
        import psycopg2
    except Exception:  # noqa: BLE001
        return None
    for uri in [u for u in uris if u]:
        try:
            conn = psycopg2.connect(uri, connect_timeout=5)
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.databasechangelog') IS NOT NULL")
                    if not cur.fetchone()[0]:
                        continue                 # the tool never ran here at all
                    cur.execute("SELECT count(*) FROM databasechangelog WHERE id LIKE %s OR id = %s",
                                (f"{key}-%", f"tag-{key}"))
                    if int(cur.fetchone()[0]) > 0:
                        return True
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return None
    return False


def project_db_uris(key: str) -> List[str]:
    """The functional database and every declared environment's — every database the deploy updates."""
    uris = [db_uri(key)]
    try:
        from core.environments import environments
        uris += [e.get("db_url") for e in (environments(key) or {}).values() if isinstance(e, dict)]
    except Exception:  # noqa: BLE001
        pass
    return [u for u in dict.fromkeys(uris) if u]


def never_deployed(key: str, cfg: Dict, workspace: str, delivered: str, base: str = "main") -> bool:
    """May the card's changeset on main still be corrected? (24 Dec 2026, ONODE-95.) Only when BOTH hold:
    the file on main is not what main's own contract generates — so the deploy's schema_versioned
    check refused it and the chain never ran it — and no database the deploy updates carries a
    changeset of this card. ONODE-95's developer hand-edited the generated rollback; the deploy
    halted before `update`, and the designer's correction was then refused as a rewrite of "a change
    that has run on real databases" — it had run nowhere, and main stayed red. Anything unreadable
    = False (refused, as before)."""
    try:
        r = subprocess.run(["git", "show", f"origin/{base}:.olympus/contracts/{key.strip().upper()}.json"],
                           cwd=workspace, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=30, env=dict(os.environ, MSYS_NO_PATHCONV="1"))
        if r.returncode != 0:
            return False
        main_contract = json.loads(r.stdout)
    except Exception:  # noqa: BLE001
        return False
    if changeset_sql(key, main_contract).strip() == delivered.strip():
        return False                             # main's file is what main's contract says: it may have run
    uris = project_db_uris(key)
    return bool(uris) and applied_in(key, uris) is False


def contract_problems(key: str, contract: Optional[dict], cfg: Optional[Dict], workspace: str = "") -> List[str]:
    """Everything that stops this contract's schema from being versioned: the undo statements
    (`rollback_problems`), and a change to a file main already carries. A delivered changeset has
    run on real databases; the tool checksums it and refuses the deploy if it changes — so the
    design is refused here, where the author can still act: a new card adds a new change."""
    if not cfg:
        return []
    delivered = delivered_card_text(workspace, cfg, key) if workspace else ""
    if is_baseline(delivered):
        return []                        # a baseline card: its schema is history, not this revision's
    problems = rollback_problems(contract) + hand_written_changeset(contract, cfg)
    if problems or not workspace:
        return problems
    want = changeset_sql(key, contract)
    problems += shipped_object_clashes(contract, [t for t in delivered_sql(workspace, cfg) if t.strip() != delivered.strip()])
    if delivered.strip() and delivered.strip() != want.strip() and not never_deployed(key, cfg, workspace, delivered):
        problems.append(
            f"{card_rel(cfg, key)} is already on main and this revision changes schema_changes / "
            f"schema_rollback. A delivered schema change has run on real databases and cannot be rewritten "
            f"(the migration tool refuses a changed changeset). Keep both lists exactly as delivered — "
            + ("this revision now declares none; " if not want.strip() else "")
            + "a further schema change belongs to a NEW card, which adds its own file.")
    return problems


_FUNC_NAME = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+([A-Za-z_][\w.]*)\s*\(", re.I)
_TRIG_NAME = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\s+([A-Za-z_]\w*)\s+.*?\bON\s+([A-Za-z_]\w*)\b", re.I | re.S)


def shipped_object_clashes(contract: Optional[dict], shipped_sql: List[str]) -> List[str]:
    """A function or trigger this contract creates that ANOTHER card's delivered changeset already
    creates (OLY-54). CREATE OR REPLACE FUNCTION would silently rewrite a function a delivered card
    relies on, and a plain CREATE TRIGGER of a name the table already has is MARK_RAN by its
    precondition — the change would never run and nothing would say so. Both are a person's call."""
    changes, _undo = statements(contract)
    shipped = "\n".join(shipped_sql or [])
    if not changes or not shipped:
        return []
    have_f = {m.group(1).lower() for m in _FUNC_NAME.finditer(shipped)}
    have_t = {(m.group(1).lower(), m.group(2).lower()) for m in _TRIG_NAME.finditer(shipped)}
    problems = []
    for st in changes:
        m = _FUNC_NAME.match(st)
        if m and m.group(1).lower() in have_f:
            problems.append(f"function {m.group(1)} already ships in another card's changeset — CREATE OR REPLACE "
                            f"would rewrite what that card relies on. Give this card's function its own name.")
        m = _TRIG_NAME.match(st)
        if m and (m.group(1).lower(), m.group(2).lower()) in have_t:
            problems.append(f"trigger {m.group(1)} on {m.group(2)} already ships in another card's changeset — "
                            f"this CREATE would be skipped as already there and never run. Give it its own name.")
    return problems


_HAND_WORDS = re.compile(
    r"by hand|hand[- ]?(?:written|edited|made|coded)|manual(?:ly)?\b|written (?:directly )?in(?:to)? (?:this|the) "
    r"(?:file|changeset)|ด้วยมือ|เขียนเอง|แก้เอง", re.I)
_NEGATION = re.compile(r"(?:\bdo\s+not|\bdon'?t|\bnever|\bnot|\bno|ห้าม|อย่า|ไม่)\W*(?:\w+\W+){0,2}$", re.I)


def _asks_by_hand(text: str) -> bool:
    """A by-hand phrase that is not negated — "do not edit by hand" (ONODE-95 wrote "do not hand-edit")
    is the right instruction, not a request."""
    return any(not _NEGATION.search(text[max(0, m.start() - 30):m.start()]) for m in _HAND_WORDS.finditer(text))


_PROCEDURAL_WORDS = re.compile(r"\b(?:triggers?|functions?|backfill(?:s|ed)?|procedures?)\b|ทริกเกอร์|ฟังก์ชัน", re.I)
_PROCEDURAL_STMT = re.compile(r"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|TRIGGER)|INSERT\s+INTO)\b", re.I)


def hand_written_changeset(contract: Optional[dict], cfg: Optional[Dict]) -> List[str]:
    """files_to_touch entries that ask for the card's changeset to be WRITTEN rather than generated
    (OLY-54, gate 1 and Prometheus's save). The file is generated from schema_changes /
    schema_rollback and the developer's Definition of Done refuses any hand edit of it
    (completion.changelog_matches_contract) — ONODE-104's first design asked for "the sync triggers
    written by hand in this file" and the next stage was certain to refuse the round. An entry that
    names the changelog folder is refused when it says by hand, or when it names a trigger / function
    / backfill the contract's schema_changes do not declare. Naming the file as generated is fine."""
    if not cfg or not isinstance(contract, dict):
        return []
    folder = changelog_dir(cfg).strip("/").lower() + "/"
    declares = any(_PROCEDURAL_STMT.match(str(s)) for s in contract.get("schema_changes") or [])
    problems = []
    for raw in contract.get("files_to_touch") or []:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        if folder not in text.replace("\\", "/").lower():
            continue
        if _asks_by_hand(text) or (_PROCEDURAL_WORDS.search(text) and not declares):
            problems.append(
                f"files_to_touch asks for the changeset to be written: “{text[:160]}”. The file under {folder} is "
                f"GENERATED from schema_changes / schema_rollback at publish, and the developer's Definition of "
                f"Done refuses a hand edit of it. Declare every function (CREATE OR REPLACE FUNCTION … AS $$ … $$), "
                f"trigger (CREATE TRIGGER …) and backfill (INSERT INTO <a table this contract creates> … ON "
                f"CONFLICT DO NOTHING) in schema_changes with its undo in schema_rollback, and name the file in "
                f"files_to_touch only as generated.")
    return problems


# ──────────────────────────────────────────────────────────────────────────── running it
def jdbc_parts(uri: str) -> Dict[str, str]:
    """A `postgresql://user:pass@host:port/db` URI as what the tool's container needs. A local
    host becomes host.docker.internal: inside the container, localhost is the container."""
    u = urlparse(str(uri or ""))
    if u.scheme not in ("postgresql", "postgres") or not u.hostname or not (u.path or "").strip("/"):
        raise ValueError("a database URI of the form postgresql://user:password@host:port/dbname is needed")
    host = "host.docker.internal" if u.hostname in ("localhost", "127.0.0.1", "::1") else u.hostname
    return {"url": f"jdbc:postgresql://{host}:{u.port or 5432}/{u.path.strip('/')}",
            "username": unquote(u.username or ""), "password": unquote(u.password or "")}


def command(cfg: Dict, workspace: str, uri: str, args: List[str]) -> Tuple[List[str], Dict[str, str]]:
    """(argv, extra env) for one tool call. Credentials travel in the child's environment and are
    named, not valued, on the command line (`-e NAME`) — they never reach a log or a process list."""
    j = jdbc_parts(uri)
    host_dir = os.path.abspath(os.path.join(workspace, changelog_dir(cfg)))
    env = {"LIQUIBASE_COMMAND_URL": j["url"], "LIQUIBASE_COMMAND_USERNAME": j["username"],
           "LIQUIBASE_COMMAND_PASSWORD": j["password"],
           "LIQUIBASE_COMMAND_CHANGELOG_FILE": os.path.basename(cfg["changelog"])}
    argv = ["docker", "run", "--rm", "--add-host=host.docker.internal:host-gateway",
            "-v", f"{host_dir}:/liquibase/changelog"]
    for name in env:
        argv += ["-e", name]
    return argv + [cfg["image"]] + list(args), env


def _run(cfg: Dict, workspace: str, uri: str, args: List[str]) -> Tuple[int, str]:
    argv, extra = command(cfg, workspace, uri, args)
    env = dict(os.environ, MSYS_NO_PATHCONV="1", **extra)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=TIMEOUT_S, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "docker is not on PATH — the project's migration tool runs in a container"
    except subprocess.TimeoutExpired:
        return 124, f"the migration tool did not answer in {TIMEOUT_S}s"
    out = (r.stdout or "") + (r.stderr or "")
    pw = extra.get("LIQUIBASE_COMMAND_PASSWORD")
    return r.returncode, (out.replace(pw, "***") if pw else out)


def _reason(out: str) -> str:
    """The tool's own words for a failure — one line."""
    for pat in (r"Exception Primary Reason:\s*(.+)", r"Unexpected error running Liquibase:\s*(.+)",
                r"Unable to find image[^\n]*", r"docker: (.+)"):
        m = re.search(pat, out or "")
        if m:
            return " ".join(m.group(0 if m.lastindex is None else 1).split())[:300]
    tail = [ln for ln in (out or "").splitlines() if ln.strip()]
    return (tail[-1] if tail else "no output")[:300]


def _counts(out: str) -> Tuple[int, int]:
    run = re.search(r"^Run:\s+(\d+)", out or "", re.M)
    prev = re.search(r"^Previously run:\s+(\d+)", out or "", re.M)
    return (int(run.group(1)) if run else 0), (int(prev.group(1)) if prev else 0)


def db_uri(issue_key: str) -> str:
    from core.config import env_value
    return env_value(f"SCHEMA_DB_{(issue_key or '').split('-')[0].upper()}") or ""


def update(issue_key: str, workspace: str, uri: str = None, cfg: Optional[Dict] = None) -> Tuple[bool, str]:
    """Bring a database up to the changelog in `workspace`. (ok, one-line report). A declared tool
    that cannot run is a FAILURE, never a skip: a deploy that quietly applied nothing is how a
    database falls behind its code."""
    cfg = cfg or declared(issue_key)
    if not cfg:
        return True, "no migrations declared"
    uri = uri or db_uri(issue_key)
    if not uri:
        return False, f"SCHEMA_DB_{(issue_key or '').split('-')[0].upper()} not configured — no database to migrate"
    if not os.path.isfile(os.path.join(workspace, cfg["changelog"])):
        return False, f"{cfg['changelog']} is not in the deployed code — the project declares migrations but has no changelog"
    try:
        rc, out = _run(cfg, workspace, uri, ["update"])
    except ValueError as e:
        return False, str(e)
    if rc != 0:
        return False, f"{cfg['tool']} update failed: {_reason(out)}"
    ran, prev = _counts(out)
    at = current_tag(issue_key, workspace, uri, cfg)
    return True, (f"{cfg['tool']} update — {ran} changeset(s) run, {prev} already there"
                  + (f"; database at {at}" if at else ""))


def current_tag(issue_key: str, workspace: str, uri: str = None, cfg: Optional[Dict] = None) -> str:
    """The newest tag the database's ledger carries ("" when it cannot be read)."""
    uri = uri or db_uri(issue_key)
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT tag FROM databasechangelog WHERE tag IS NOT NULL "
                            "ORDER BY orderexecuted DESC LIMIT 1")
                row = cur.fetchone()
                return str(row[0]) if row else ""
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return ""


def pending(issue_key: str, workspace: str, uri: str = None, cfg: Optional[Dict] = None) -> Tuple[bool, str]:
    """(ok, the tool's status): which changesets the database has not received."""
    cfg = cfg or declared(issue_key)
    if not cfg:
        return True, "no migrations declared"
    rc, out = _run(cfg, workspace, uri or db_uri(issue_key), ["status", "--verbose"])
    if rc != 0:
        return False, _reason(out)
    lines = [ln.strip() for ln in out.splitlines()
             if "is up to date" in ln or "have not been applied" in ln or "::" in ln]
    return True, "\n".join(lines) or "status gave no verdict"


def rollback_to(issue_key: str, workspace: str, tag: str, uri: str = None, cfg: Optional[Dict] = None,
                preview: bool = False) -> Tuple[bool, str]:
    """Take a database back to the state it had at `tag` (a card key). `preview` shows the SQL and
    runs nothing. The undo of every later changeset runs, newest first — data in what they added
    goes with it; that is what taking a schema back means."""
    cfg = cfg or declared(issue_key)
    if not cfg:
        return False, "no migrations declared — nothing to roll back with"
    rc, out = _run(cfg, workspace, uri or db_uri(issue_key),
                   ["rollback-sql" if preview else "rollback", f"--tag={tag.strip().upper()}"])
    if rc != 0:
        return False, f"rollback to {tag} failed: {_reason(out)}"
    if preview:
        sql = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith(("--", "#", "Liquibase", "Starting"))
               and "databasechangelog" not in ln.lower()]
        return True, "\n".join(sql)
    done = [d for d in re.findall(r"Rolling Back Changeset:\s*(\S+)", out) if "::tag-" not in d]
    # Liquibase rolls back to JUST BEFORE the tag's own changeset, so the ledger loses the tag it
    # was asked to return to (seen in the trial: schema at the card, tag gone). Running forward to
    # that tag again re-applies nothing but the tag row, and the database says where it is.
    _run(cfg, workspace, uri or db_uri(issue_key), ["update-to-tag", f"--tag={tag.strip().upper()}"])
    return True, f"rolled back {len(done)} change(s); database at {tag.strip().upper()}"


def build_at(issue_key: str, workspace: str, tag: str, uri: str, cfg: Optional[Dict] = None) -> Tuple[bool, str]:
    """Bring a database (an EMPTY one, to test an older version) up to `tag` and no further."""
    cfg = cfg or declared(issue_key)
    if not cfg:
        return False, "no migrations declared"
    rc, out = _run(cfg, workspace, uri, ["update-to-tag", f"--tag={tag.strip().upper()}"])
    if rc != 0:
        return False, f"update-to-tag {tag} failed: {_reason(out)}"
    ran, prev = _counts(out)
    return True, f"{ran} changeset(s) run, {prev} already there; database at {tag.strip().upper()}"
