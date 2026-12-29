# -*- coding: utf-8 -*-
"""A contract may declare a function, a trigger and a backfill (29 Dec 2026, OLY-54).

ONODE-104's first design (26 Dec 2026) — a shared parent table pass_registry kept in step with passes
and passes_quarantine by triggers, its existing ids filled once — was right and could not be delivered:
the schema gate refused CREATE FUNCTION / CREATE TRIGGER / INSERT, the developer's Definition of Done
refuses a hand edit of the generated changeset, and a function body's `;` needs splitStatements:false.
Prometheus wrote "the sync triggers written by hand in this file" into files_to_touch and gate 1 did not
see the contradiction.

The fixture `evals/fixtures/oly54/pass_registry_contract.json` is that design as it stands after
ONODE-104 (the ONODE-106 shape). Live, 29 Dec 2026, ONODE's real changelog from origin/main + the
fixture's generated changeset on a throwaway Postgres 16 through `olympus-liquibase:5.0-pg`: empty
database → 39 changesets, database at the fixture's tag; a normal pass cancels, a pass_id in neither
table is refused (23503), the quarantine script keeps the cancellation, deleting the quarantine row
cascades it; a database with data at ONODE-104 → the backfill registers every existing id, a second
update runs nothing; rollback to ONODE-104 removes the table, 4 triggers, 2 functions and the key and
deletes no row of a delivered table; forward again works — 16/16.

No LLM, no git, no Docker.   Run: python evals/test_procedural_schema.py
"""
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core import migrations as mg  # noqa: E402
from core.schema_gate import validate_schema_changes  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    if not cond:
        FAILURES.append(name)


FIXTURE = json.load(open(os.path.join(ROOT, "evals", "fixtures", "oly54", "pass_registry_contract.json"),
                         encoding="utf-8"))
CFG = mg.normalise({"tool": "liquibase", "changelog": "db/changelog/master.yaml"})
REASON = [{"field": "passes", "reason": "a trigger keeps pass_registry in step"}]


def gate(stmts, reasons=None):
    return validate_schema_changes(stmts, reasons)


def has(errors, *words):
    return any(all(w.lower() in e.lower() for w in words) for e in errors)


print("§1 the pass_registry design passes every gate")
check("schema gate", gate(FIXTURE["schema_changes"], FIXTURE["breaking_changes"]) == [],
      gate(FIXTURE["schema_changes"], FIXTURE["breaking_changes"]))
check("rollback", mg.rollback_problems(FIXTURE) == [], mg.rollback_problems(FIXTURE))
check("files_to_touch names the file as generated", mg.hand_written_changeset(FIXTURE, CFG) == [])

print("§2 a function")
FN = "CREATE OR REPLACE FUNCTION f() RETURNS trigger AS $$ BEGIN INSERT INTO reg (id) VALUES (NEW.id); RETURN NEW; END; $$ LANGUAGE plpgsql"
NEW_TABLE = "CREATE TABLE IF NOT EXISTS reg (id integer PRIMARY KEY)"
check("writing a table this contract creates: allowed", gate([NEW_TABLE, FN]) == [], gate([NEW_TABLE, FN]))
check("without OR REPLACE: refused", has(gate([NEW_TABLE, FN.replace("OR REPLACE ", "")]), "OR REPLACE"))
check("writing a delivered table: refused, named",
      has(gate([NEW_TABLE, FN.replace("INSERT INTO reg", "UPDATE passes SET status = 'X' WHERE id = NEW.id; INSERT INTO reg")]),
          "writes passes"))
check("DELETE FROM a delivered table in a body: refused",
      has(gate([NEW_TABLE, FN.replace("INSERT INTO reg (id) VALUES (NEW.id)", "DELETE FROM passes WHERE id = NEW.id")]),
          "writes passes"))
check("reading a delivered table: allowed",
      gate([NEW_TABLE, FN.replace("BEGIN", "BEGIN IF EXISTS (SELECT 1 FROM passes WHERE id = NEW.id) THEN NULL; END IF;")]) == [])
check("a `--` comment in the body: refused", has(gate([NEW_TABLE, FN.replace("BEGIN", "BEGIN -- note\n")]), "comment"))
check("EXECUTE (dynamic SQL): refused",
      has(gate([NEW_TABLE, FN.replace("INSERT INTO reg (id) VALUES (NEW.id)", "EXECUTE 'DELETE FROM passes'")]), "EXECUTE"))
check("no dollar-quoted body: refused",
      has(gate(["CREATE OR REPLACE FUNCTION g() RETURNS int AS 'select 1' LANGUAGE sql"]), "dollar"))

print("§3 a trigger")
TRG = "CREATE TRIGGER t1 AFTER INSERT ON passes FOR EACH ROW EXECUTE FUNCTION f()"
check("on a delivered table with no reason: refused, names the table", has(gate([TRG]), "passes", "breaking_changes"))
check("with a reason naming another table: refused", has(gate([TRG], [{"field": "orders", "reason": "x"}]), "passes"))
check("with a reason naming the table: allowed", gate([TRG], REASON) == [], gate([TRG], REASON))
check("on a table this contract creates: no reason needed",
      gate([NEW_TABLE, "CREATE TRIGGER t2 AFTER INSERT ON reg FOR EACH ROW EXECUTE FUNCTION f()"]) == [])
check("CREATE OR REPLACE TRIGGER: allowed with a reason",
      gate([TRG.replace("CREATE TRIGGER", "CREATE OR REPLACE TRIGGER")], REASON) == [])
check("a malformed trigger: refused with the shape", has(gate(["CREATE TRIGGER t3 ON passes"], REASON), "FOR EACH ROW"))
check("DROP TRIGGER IF EXISTS before its CREATE: allowed",
      gate(["DROP TRIGGER IF EXISTS t1 ON passes", TRG], REASON) == [])
check("DROP TRIGGER IF EXISTS alone: refused", has(gate(["DROP TRIGGER IF EXISTS t1 ON passes"], REASON), "only as the step"))
check("DROP TRIGGER IF EXISTS of another name: refused",
      has(gate(["DROP TRIGGER IF EXISTS t9 ON passes", TRG], REASON), "only as the step"))
check("DROP TRIGGER without IF EXISTS: refused as not additive", has(gate(["DROP TRIGGER t1 ON passes"], REASON), "NOT additive"))

print("§4 a backfill")
FILL = "INSERT INTO reg (id) SELECT id FROM passes ON CONFLICT DO NOTHING"
check("into a table this contract creates, ON CONFLICT DO NOTHING: allowed", gate([NEW_TABLE, FILL]) == [])
check("ON CONFLICT (id) DO NOTHING: allowed", gate([NEW_TABLE, FILL.replace("CONFLICT", "CONFLICT (id)")]) == [])
check("without ON CONFLICT: refused", has(gate([NEW_TABLE, FILL.replace(" ON CONFLICT DO NOTHING", "")]), "ON CONFLICT"))
check("into a delivered table: refused",
      has(gate(["INSERT INTO passes (id) SELECT 1 ON CONFLICT DO NOTHING"]), "INSERT INTO passes", "person"))

print("§5 still refused: changing what ships (OLY-54 item 3)")
for stmt in ("DELETE FROM passes WHERE id = 1", "UPDATE passes SET status = 'X'", "TRUNCATE passes",
             "ALTER TABLE passes DROP COLUMN plate", "ALTER TABLE passes RENAME COLUMN plate TO p",
             "ALTER TABLE passes ALTER COLUMN months TYPE bigint", "DROP FUNCTION IF EXISTS f()"):
    check(f"refused: {stmt[:44]}", has(gate([stmt], REASON), "NOT additive"))

print("§6 the undo")
def rb(changes, undo):
    return mg.rollback_problems({"schema_changes": changes, "schema_rollback": undo})
check("DROP FUNCTION / DROP TRIGGER are undos",
      rb([NEW_TABLE, FN, TRG], ["DROP TABLE IF EXISTS reg", "DROP FUNCTION IF EXISTS f()", "DROP TRIGGER IF EXISTS t1 ON passes"]) == [])
check("`empty` for the DROP TRIGGER IF EXISTS before a CREATE", rb(["DROP TRIGGER IF EXISTS t1 ON passes", TRG],
                                                                   ["empty", "DROP TRIGGER IF EXISTS t1 ON passes"]) == [])
check("`empty` for a backfill of a table this contract creates", rb([NEW_TABLE, FILL], ["DROP TABLE IF EXISTS reg", "empty"]) == [])
check("`empty` for a CREATE TRIGGER: refused", has(rb([TRG], ["empty"]), "empty"))
check("`empty` for a backfill of a delivered table: refused",
      has(rb(["INSERT INTO passes (id) SELECT 1 ON CONFLICT DO NOTHING"], ["empty"]), "empty"))
check("a DELETE as an undo: refused", has(rb([NEW_TABLE, FILL], ["DROP TABLE IF EXISTS reg", "DELETE FROM reg"]), "not an undo"))

print("§7 the generated changeset")
sql = mg.changeset_sql("ONODE-999", FIXTURE)
blocks = sql.split("--changeset ")[1:]
check("10 changesets", len(blocks) == 10, len(blocks))
check("splitStatements:false exactly on the two function changesets",
      [i for i, b in enumerate(blocks, 1) if "splitStatements:false" in b.splitlines()[0]] == [2, 3])
check("`--rollback empty` with no semicolon, twice", sql.count("--rollback empty\n") == 2 and "--rollback empty;" not in sql)
check("a plain CREATE TRIGGER gets a pg_trigger precondition", sql.count("FROM pg_trigger") == 4)
check("CREATE OR REPLACE TRIGGER gets none",
      mg.precondition("CREATE OR REPLACE TRIGGER t1 AFTER INSERT ON passes FOR EACH ROW EXECUTE FUNCTION f()") == "")
check("the same contract gives the same bytes", mg.changeset_sql("ONODE-999", FIXTURE) == sql)
OLD = {"schema_changes": ["ALTER TABLE passes ADD COLUMN IF NOT EXISTS note text"],
       "schema_rollback": ["ALTER TABLE passes DROP COLUMN IF EXISTS note"]}
check("a contract without procedural statements: bytes as before",
      mg.changeset_sql("ONODE-1", OLD).split("\n", 4)[4] ==
      "--changeset olympus:ONODE-1-1\nALTER TABLE passes ADD COLUMN IF NOT EXISTS note text;\n"
      "--rollback ALTER TABLE passes DROP COLUMN IF EXISTS note;\n", mg.changeset_sql("ONODE-1", OLD))

print("§8 files_to_touch may not ask for the changeset to be written (OLY-54 item 5, gate 1)")
def hw(entries, changes=None):
    return mg.hand_written_changeset({"files_to_touch": entries, "schema_changes": changes or []}, CFG)
V1 = ("db/changelog/cards/ONODE-104.sql (new changeset: pass_registry table, the sync triggers written by hand in "
      "this file, drop the two ONODE-102 keys, add the single pass_registry key NOT VALID)")
check("ONODE-104's first files_to_touch: refused", len(hw([V1])) == 1, hw([V1]))
check("…even when the contract declares triggers (it says by hand)", len(hw([V1], [TRG])) == 1)
check("a trigger named for the file when schema_changes declare none: refused",
      len(hw(["db/changelog/cards/ONODE-9.sql (add the audit trigger)"])) == 1)
check("the same entry when schema_changes declare it: allowed",
      hw(["db/changelog/cards/ONODE-9.sql (add the audit trigger)"], [TRG]) == [])
check("Thai: เขียน trigger ด้วยมือ — refused", len(hw(["db/changelog/cards/ONODE-9.sql (เขียน trigger ด้วยมือ)"])) == 1)
for ok in ("db/changelog/cards/ONODE-95.sql (generated from schema_changes / schema_rollback — do not hand-edit)",
           "db/changelog/cards/ONODE-9.sql (generated — never edit by hand)",
           "db/changelog/cards/ONODE-9.sql (ห้ามแก้ด้วยมือ)",
           "db/changelog/master.yaml (include cards/ONODE-9.sql + tagDatabase tag ONODE-9)",
           "src/passes/registry.ts (call the function by hand)"):
    check(f"allowed: {ok[:60]}", hw([ok]) == [], hw([ok]))
check("no migrations declared: nothing to judge", mg.hand_written_changeset({"files_to_touch": [V1]}, None) == [])
check("the folder follows the project's changelog",
      mg.hand_written_changeset({"files_to_touch": [V1.replace("db/changelog", "api/db/changelog")]},
                                mg.normalise({"tool": "liquibase", "changelog": "api/db/changelog/master.yaml"})) != [])

print("§9 a function or trigger another card already ships")
SHIPPED = ["--changeset olympus:ONODE-50-1 splitStatements:false\nCREATE OR REPLACE FUNCTION audit_row() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql;\n"
           "--changeset olympus:ONODE-50-2\nCREATE TRIGGER audit_passes AFTER INSERT ON passes FOR EACH ROW EXECUTE FUNCTION audit_row();\n"]
def clash(changes):
    return mg.shipped_object_clashes({"schema_changes": changes}, SHIPPED)
check("same function name: refused", has(clash([FN.replace(" f()", " audit_row()")]), "audit_row", "already ships"))
check("same trigger on the same table: refused",
      has(clash(["CREATE TRIGGER audit_passes AFTER INSERT ON passes FOR EACH ROW EXECUTE FUNCTION f()"]), "audit_passes"))
check("same trigger name on another table: allowed",
      clash(["CREATE TRIGGER audit_passes AFTER INSERT ON reg FOR EACH ROW EXECUTE FUNCTION f()"]) == [])
check("new names: allowed", clash([FN, TRG]) == [])

print("§10 registered and declared")
from core.guardrails import REGISTRY  # noqa: E402
reg = {g.id if hasattr(g, "id") else g["id"] for g in (REGISTRY.values() if isinstance(REGISTRY, dict) else REGISTRY)}
check("review.changeset_generated is registered", "review.changeset_generated" in reg)
role = open(os.path.join(ROOT, "agents", "themis", "role.md"), encoding="utf-8").read()
check("Themis declares it", "- review.changeset_generated" in role)
skill = open(os.path.join(ROOT, "agents", "prometheus", "skills", "10-role-and-contract.md"), encoding="utf-8").read()
check("Prometheus's skill names the three forms", all(w in skill for w in ("CREATE OR REPLACE FUNCTION", "CREATE TRIGGER", "ON CONFLICT DO NOTHING")))

print()
print("ALL PASS" if not FAILURES else f"{len(FAILURES)} FAILED: {FAILURES}")
sys.exit(1 if FAILURES else 0)
