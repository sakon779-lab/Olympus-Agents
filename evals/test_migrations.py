# -*- coding: utf-8 -*-
"""A project's schema as versioned changes its repo carries (core/migrations, 16 Nov 2026).

The user's design: SQL kept per version next to the code, so a database can say which version it
is at, be taken back when a release goes wrong, and be built at an older version to test against.
Until that day a contract's `schema_changes` were executed on the QA database and replayed whole
on every extra environment; nothing recorded what a database had received and nothing could undo
it — and ONODE's schema came from three places.

What this proves with no Docker, no database and no network (the tool itself was driven live
against a scratch Postgres the same day — see the incident note):
  1. the declaration: none = the old path; an unknown tool is loud
  2. the card's file is a pure function of its contract; a non-idempotent statement gets a guard
  3. the master changelog only grows at its end, each card followed by its tag
  4. the file must say what the contract says (hand edits, a missing include, a missing tag)
  5. the contract gate: every change carries its undo; a delivered change is never rewritten
  6. how the tool is called: credentials in the child's environment, never on the command line
  7. update(): the tool's verdict, in one line; a declared tool that cannot run is a failure
  8. the wiring: Prometheus's gate, the publish, Hermes's deploy, every extra environment

Run: python evals/test_migrations.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import core.migrations as mg  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:900])


def raises(fn):
    try:
        fn()
    except ValueError as e:
        return str(e)
    return ""


print("== 1. the declaration ==")
check("nothing declared → None (schema_changes are executed directly, as before)",
      mg.normalise(None) is None and mg.normalise({}) is None)
cfg = mg.normalise({"tool": "Liquibase"})
check("tool alone: the default changelog path and the image with the driver",
      cfg == {"tool": "liquibase", "changelog": "db/changelog/master.yaml", "image": mg.DEFAULT_IMAGE}, cfg)
check("an unknown tool is loud — a typo never falls back to the old path silently",
      "flyway" in raises(lambda: mg.normalise({"tool": "flyway"})) and raises(lambda: mg.normalise("liquibase")))
check("a card's own file sits next to the master", mg.card_rel(cfg, "onode-70") == "db/changelog/cards/ONODE-70.sql")

print("\n== 2. the card's file is a pure function of its contract ==")
C = {"ticket": "ZZM-2",
     "schema_changes": ["ALTER TABLE passes ADD COLUMN IF NOT EXISTS channel text NOT NULL DEFAULT 'web'",
                        "ALTER TABLE passes ADD CONSTRAINT passes_txn_id_not_blank CHECK (length(btrim(txn_id)) > 0) NOT VALID;",
                        "CREATE UNIQUE INDEX IF NOT EXISTS passes_txn_id_unique\n   ON passes (txn_id)"],
     "schema_rollback": ["ALTER TABLE passes DROP COLUMN IF EXISTS channel",
                         "ALTER TABLE passes DROP CONSTRAINT IF EXISTS passes_txn_id_not_blank",
                         "DROP INDEX IF EXISTS passes_txn_id_unique"]}
sql = mg.changeset_sql("zzm-2", C)
check("formatted SQL, one changeset per statement, ids from the card key",
      sql.startswith("--liquibase formatted sql\n") and sql.count("--changeset olympus:ZZM-2-") == 3
      and "--changeset olympus:ZZM-2-3" in sql, sql)
check("each change is followed by ITS undo",
      "DEFAULT 'web';\n--rollback ALTER TABLE passes DROP COLUMN IF EXISTS channel;" in sql
      and "ON passes (txn_id);\n--rollback DROP INDEX IF EXISTS passes_txn_id_unique;" in sql, sql)
check("the same contract gives the same bytes (the tool checksums what it applied)",
      mg.changeset_sql("ZZM-2", C) == sql and mg.changeset_sql("ZZM-2", dict(C)) == sql)
check("ADD CONSTRAINT has no IF NOT EXISTS in Postgres → guarded by a precondition, marked ran when it is there",
      "--preconditions onFail:MARK_RAN onError:HALT\n--precondition-sql-check expectedResult:0 SELECT count(*) "
      "FROM pg_constraint WHERE conname = 'passes_txn_id_not_blank'\nALTER TABLE passes ADD CONSTRAINT" in sql, sql)
check("an idempotent statement (IF NOT EXISTS) needs no guard",
      mg.precondition(C["schema_changes"][0]) == "" and mg.precondition(C["schema_changes"][2]) == "")
check("a baseline CREATE TABLE / CREATE INDEX / ADD COLUMN without IF NOT EXISTS is guarded too",
      "table_name = 'passes'" in mg.precondition("CREATE TABLE passes (id serial)")
      and "indexname = 'i1'" in mg.precondition("CREATE UNIQUE INDEX i1 ON t (c)")
      and "column_name = 'c'" in mg.precondition("ALTER TABLE t ADD COLUMN c int")
      and "expectedResult:1" in mg.precondition("ALTER TABLE t DROP CONSTRAINT old_check"))
check("a contract that changes no schema writes nothing", mg.changeset_sql("ZZM-3", {"schema_changes": []}) == ""
      and mg.changeset_sql("ZZM-3", None) == "")

print("\n== 3. the master changelog ==")
m1 = mg.master_with("", "ZZM-1")
m2 = mg.master_with(m1, "zzm-2")
check("a card is an include followed by its tag",
      m1 == "databaseChangeLog:\n  - include: {file: cards/ZZM-1.sql, relativeToChangelogFile: true}\n"
            "  - changeSet: {id: tag-ZZM-1, author: olympus, changes: [{tagDatabase: {tag: ZZM-1}}]}\n", m1)
check("the next card goes at the END — order is history", mg.master_keys(m2) == ["ZZM-1", "ZZM-2"] and m2.startswith(m1.rstrip("\n")))
check("adding a card that is there changes nothing", mg.master_with(m2, "ZZM-1") == m2 and mg.master_with(m2, "ZZM-2") == m2)

print("\n== 4. the file must say what the contract says ==")
ws = tempfile.mkdtemp(prefix="mg_eval_")
written = mg.write_card(ws, "ZZM-2", C, cfg)
check("write_card writes the card's file and adds it to the master",
      written == ["db/changelog/cards/ZZM-2.sql", "db/changelog/master.yaml"]
      and open(os.path.join(ws, written[0]), encoding="utf-8").read() == sql, written)
check("…a second call writes nothing", mg.write_card(ws, "ZZM-2", C, cfg) == [])
check("…a project that declares no migrations gets no file", mg.write_card(tempfile.mkdtemp(), "ZZM-2", C, None) == [])
check("as written, the checkout agrees with the contract", mg.file_problems(ws, "ZZM-2", C, cfg) == [])
card = os.path.join(ws, "db/changelog/cards/ZZM-2.sql")
text = open(card, encoding="utf-8").read()
with open(card, "w", encoding="utf-8") as f:
    f.write(text.replace("DEFAULT 'web'", "DEFAULT 'app'"))
p = mg.file_problems(ws, "ZZM-2", C, cfg)
check("a hand-edited file is refused, with the command that regenerates it",
      len(p) == 1 and "does not say what the contract" in p[0] and "tools.db_version ZZM-2 --write" in p[0], p)
with open(card, "w", encoding="utf-8") as f:
    f.write(text)
master = os.path.join(ws, "db/changelog/master.yaml")
with open(master, "w", encoding="utf-8") as f:
    f.write("databaseChangeLog:\n")
check("a card the master does not include would never run", any("does not include" in x for x in mg.file_problems(ws, "ZZM-2", C, cfg)))
with open(master, "w", encoding="utf-8") as f:
    f.write("databaseChangeLog:\n  - include: {file: cards/ZZM-2.sql, relativeToChangelogFile: true}\n")
check("…and one with no tag after it could not be returned to", any("no tag ZZM-2" in x for x in mg.file_problems(ws, "ZZM-2", C, cfg)))
os.remove(card)
check("a missing file is said plainly", any("is missing" in x for x in mg.file_problems(ws, "ZZM-2", C, cfg)))
check("a contract with no schema change asks nothing of the checkout", mg.file_problems(ws, "ZZM-9", {"schema_changes": []}, cfg) == [])

print("\n== 5. the contract gate ==")
check("changes with their undos, pair for pair → nothing to say", mg.rollback_problems(C) == [])
p = mg.rollback_problems(dict(C, schema_rollback=[]))
check("schema_changes without schema_rollback is refused, with the undo of each kind of change",
      len(p) == 1 and "schema_rollback none" in p[0] and "DROP COLUMN IF EXISTS" in p[0] and "same order" in p[0], p)
p = mg.rollback_problems(dict(C, schema_rollback=C["schema_rollback"][:2]))
check("one undo per change", any("2 statement(s) for 3" in x for x in p), p)
p = mg.rollback_problems(dict(C, schema_rollback=["UPDATE passes SET channel = NULL", C["schema_changes"][1], "DROP INDEX IF EXISTS x"]))
check("an undo DROPs what was added — an UPDATE, or the change repeated, is not one",
      any("schema_rollback[0] is not an undo" in x for x in p) and any("schema_rollback[1] repeats" in x for x in p), p)
check("restoring a dropped constraint is an undo",
      mg.rollback_problems({"schema_changes": ["ALTER TABLE t DROP CONSTRAINT c"],
                            "schema_rollback": ["ALTER TABLE t ADD CONSTRAINT c CHECK (x > 0) NOT VALID"]}) == [])
check("no schema change, no undo: nothing to say", mg.rollback_problems({"schema_changes": []}) == [] and mg.rollback_problems(None) == [])
check("a project that declares no migrations is never asked for an undo",
      mg.contract_problems("ZZM-2", dict(C, schema_rollback=[]), None) == [])


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(r.stdout + r.stderr)


repo = tempfile.mkdtemp(prefix="mg_repo_")
git(repo, "init", "-q")
mg.write_card(repo, "ZZM-2", C, cfg)
git(repo, "add", "-A")
git(repo, "commit", "-q", "-m", "ZZM-2: schema")
git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
check("a revision that keeps the delivered schema as it is passes", mg.contract_problems("ZZM-2", C, cfg, repo) == [])
C2 = dict(C, schema_changes=C["schema_changes"][:2] + ["CREATE UNIQUE INDEX IF NOT EXISTS other ON passes (plate)"],
          schema_rollback=C["schema_rollback"][:2] + ["DROP INDEX IF EXISTS other"])
p = mg.contract_problems("ZZM-2", C2, cfg, repo)
check("a revision that REWRITES a schema change main already carries is refused: a new card adds a new change",
      len(p) == 1 and "already on main" in p[0] and "NEW card" in p[0], p)
p = mg.contract_problems("ZZM-2", dict(C, schema_changes=[], schema_rollback=[]), cfg, repo)
check("…and so is a revision that drops it", len(p) == 1 and "declares none" in p[0], p)
check("a card whose file is not on main yet may still change its schema freely",
      mg.contract_problems("ZZM-7", C2, cfg, repo) == [])

# THE BASELINE: files a person wrote from the schema a database already had (ONODE's first six
# schema cards). Their contracts predate schema_rollback, so a generated file would differ — and
# overwriting one would change a changeset every database has already run.
BASE_SQL = ("--liquibase formatted sql\n-- ZZM-0: the passes table. BASELINE — written from the schema the databases had.\n\n"
            "--changeset olympus:ZZM-0-1\nCREATE TABLE passes (id serial primary key);\n--rollback DROP TABLE IF EXISTS passes;\n")
OLD = {"ticket": "ZZM-0", "schema_changes": ["CREATE TABLE IF NOT EXISTS passes (id serial primary key)"]}
check("a file whose header says BASELINE is recognised; a generated one is not",
      mg.is_baseline(BASE_SQL) and not mg.is_baseline(sql) and not mg.is_baseline(""))
bws = tempfile.mkdtemp(prefix="mg_base_")
git(bws, "init", "-q")
os.makedirs(os.path.join(bws, "db/changelog/cards"))
with open(os.path.join(bws, "db/changelog/cards/ZZM-0.sql"), "w", encoding="utf-8", newline="\n") as f:
    f.write(BASE_SQL)
with open(os.path.join(bws, "db/changelog/master.yaml"), "w", encoding="utf-8", newline="\n") as f:
    f.write(mg.master_with("", "ZZM-0"))
git(bws, "add", "-A")
git(bws, "commit", "-q", "-m", "baseline")
git(bws, "update-ref", "refs/remotes/origin/main", "HEAD")
check("the deploy does not compare a baseline file with what its old contract would generate",
      mg.file_problems(bws, "ZZM-0", OLD, cfg) == [])
check("publishing a revision of that card never rewrites the baseline file",
      mg.write_card(bws, "ZZM-0", dict(OLD, schema_rollback=["DROP TABLE IF EXISTS passes"]), cfg) == []
      and open(os.path.join(bws, "db/changelog/cards/ZZM-0.sql"), encoding="utf-8").read() == BASE_SQL)
check("…and the revision is not asked to restate a schema that is history (no schema_rollback demanded)",
      mg.contract_problems("ZZM-0", OLD, cfg, bws) == [])

print("\n== 6. how the tool is called ==")
j = mg.jdbc_parts("postgresql://onode:s3cr%40t@localhost:5442/onode")
check("a local database is reached through host.docker.internal; the password is URL-decoded",
      j == {"url": "jdbc:postgresql://host.docker.internal:5442/onode", "username": "onode", "password": "s3cr@t"}, j)
check("another host is kept, the port defaults",
      mg.jdbc_parts("postgres://u:p@db.internal/app")["url"] == "jdbc:postgresql://db.internal:5432/app")
check("anything that is not a Postgres URI is refused", raises(lambda: mg.jdbc_parts("mysql://u:p@h/db")) and raises(lambda: mg.jdbc_parts("")))
argv, env = mg.command(cfg, ws, "postgresql://onode:s3cr%40t@localhost:5442/onode", ["update"])
check("the credentials travel in the child's environment — named, never valued, on the command line",
      "s3cr@t" not in " ".join(argv) and "onode:s3cr" not in " ".join(argv)
      and env["LIQUIBASE_COMMAND_PASSWORD"] == "s3cr@t" and argv.count("-e") == len(env)
      and "LIQUIBASE_COMMAND_PASSWORD" in argv, argv)
check("the changelog folder is mounted, the master named, the host gateway added, the command last",
      any(a.endswith(":/liquibase/changelog") for a in argv) and env["LIQUIBASE_COMMAND_CHANGELOG_FILE"] == "master.yaml"
      and "--add-host=host.docker.internal:host-gateway" in argv and argv[-2:] == [mg.DEFAULT_IMAGE, "update"], argv)

print("\n== 7. update(): the tool's verdict ==")
mg.write_card(ws, "ZZM-2", C, cfg)
_real_run, _real_tag = mg._run, mg.current_tag
CALLS = []
OK_OUT = ("Running Changeset: cards/ZZM-2.sql::ZZM-2-1::olympus\n\nUPDATE SUMMARY\nRun:                          4\n"
          "Previously run:               6\nFiltered out:                 0\n-------------------------------\n"
          "Total change sets:           10\n\nLiquibase command 'update' was executed successfully.\n")
try:
    mg.current_tag = lambda *a, **k: "ZZM-2"
    mg._run = lambda c, w, u, args: CALLS.append((u, args)) or (0, OK_OUT)
    ok, rep = mg.update("ZZM-2", ws, "postgresql://u:p@localhost:5442/d", cfg)
    check("a run is reported in one line: how many ran, how many were there, where the database is",
          ok and rep == "liquibase update — 4 changeset(s) run, 6 already there; database at ZZM-2"
          and CALLS[-1][1] == ["update"], rep)
    mg._run = lambda c, w, u, args: (1, "ERROR: Exception Details\nERROR: Exception Primary Reason:  Validation Failed:\n"
                                        "     1 changesets check sum\n")
    ok, rep = mg.update("ZZM-2", ws, "postgresql://u:p@localhost:5442/d", cfg)
    check("a failure carries the tool's own reason (a changed changeset: Validation Failed)",
          not ok and "Validation Failed" in rep, rep)
    mg._run = lambda c, w, u, args: (127, "docker is not on PATH — the project's migration tool runs in a container")
    ok, rep = mg.update("ZZM-2", ws, "postgresql://u:p@localhost:5442/d", cfg)
    check("a declared tool that cannot run is a FAILURE, never a skip", not ok and "docker is not on PATH" in rep, rep)
    ok, rep = mg.update("ZZM-2", tempfile.mkdtemp(), "postgresql://u:p@localhost:5442/d", cfg)
    check("declared, but the deployed code has no changelog → failure", not ok and "has no changelog" in rep, rep)
    _du = mg.db_uri
    mg.db_uri = lambda k: ""
    ok, rep = mg.update("ZZM-2", ws, None, cfg)
    mg.db_uri = _du
    check("no database configured → failure, naming the variable", not ok and "SCHEMA_DB_ZZM" in rep, rep)
    mg._run = lambda c, w, u, args: CALLS.append((u, args)) or (0, "Rolling Back Changeset: master.yaml::tag-ZZM-2::olympus\n"
                                                                    "Rolling Back Changeset: cards/ZZM-2.sql::ZZM-2-3::olympus\n"
                                                                    "Rolling Back Changeset: cards/ZZM-2.sql::ZZM-2-2::olympus\n")
    CALLS.clear()
    ok, rep = mg.rollback_to("ZZM-2", ws, "zzm-1", "postgresql://u:p@localhost:5442/d", cfg)
    check("a rollback counts the CHANGES it undid (not the tag rows) and puts the tag back in the ledger",
          ok and rep == "rolled back 2 change(s); database at ZZM-1"
          and [c[1] for c in CALLS] == [["rollback", "--tag=ZZM-1"], ["update-to-tag", "--tag=ZZM-1"]], (rep, CALLS))
finally:
    mg._run, mg.current_tag = _real_run, _real_tag
_dp = mg.declared
mg.declared = lambda k: None
check("a project that declares nothing: update says so and succeeds (the old ritual runs instead)",
      mg.update("ZZM-2", ws) == (True, "no migrations declared"))
mg.declared = _dp

print("\n== 8. the wiring ==")
src = lambda *parts: open(os.path.join(ROOT, *parts), encoding="utf-8").read()   # noqa: E731
h = src("agents", "hermes", "agent.py")
check("Hermes: declared → the file is checked against the contract, THEN the tool runs; else the old ritual",
      h.index("_mg.declared(issue_key)") < h.index("_mg.file_problems(ws, issue_key, _contract, _mcfg)")
      < h.index("_mg.update(issue_key, ws, cfg=_mcfg)") < h.index("mig_ok, mig_report = apply_schema_changes(issue_key,"))
check("…and a deploy halts on either", "the database changelog does not say what the contract says" in h
      and "could not be brought up to the changelog" in h)
e = src("core", "environments.py")
check("every extra environment is brought up to the same changelog (a fresh one is built from the first card)",
      "_mg.update(issue_key, workspace, uri=e[\"db_url\"], cfg=versioned)" in e)
a = src("core", "tools", "apollo_client.py")
check("publishing a contract writes the card's file in the same commit",
      a.index("_mg.write_card(workspace, issue_key, contract, _mg.declared(issue_key))") < a.index("commit_and_push_paths(workspace, rels"))
from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pa  # noqa: E402
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402

check("both gates are registered and declared by their roles",
      "contract.schema_versioned" in REGISTRY and "contract.schema_versioned" in load_role("Prometheus").guardrails
      and "deploy.schema_versioned" in REGISTRY and "deploy.schema_versioned" in load_role("Hermes").guardrails)
_d = mg.declared
try:
    mg.declared = lambda k: cfg
    errs = pa._check_schema_versioned(dict(C, schema_rollback=[]))
    check("Prometheus's gate: in a versioned project a change without its undo is refused",
          len(errs) == 1 and "schema_rollback none" in errs[0], errs)
    mg.declared = lambda k: None
    check("…and in a project that declares nothing the gate is silent", pa._check_schema_versioned(dict(C, schema_rollback=[])) == [])
finally:
    mg.declared = _d
check("Prometheus is told what schema_rollback is, and that he never writes the file",
      "`schema_rollback`" in pa.SYSTEM_PROMPT and "you never write that file" in pa.SYSTEM_PROMPT)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
