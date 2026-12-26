# -*- coding: utf-8 -*-
"""SCRUM-55: ORM↔live-DB gate — ทิศกลับของ migration ritual

หลัก: คอลัมน์ที่ ORM ใน merged code ต้องการ ต้องมีจริงใน live QA DB หลัง ritual apply แล้ว
ถ้าไม่มี = code เพิ่มคอลัมน์ที่ contract ไม่ได้ประกาศ (create_all ไม่ ALTER ของเก่า) → ต้อง fail
พร้อมบอก statement ที่ copy ไปใส่ schema_changes ได้เลย · fail-open เมื่อเช็คไม่ได้
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hermes"

import core.schema_gate as sg

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


MODELS_SRC = '''
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Numeric, ForeignKey

class Owner(Base):
    __tablename__ = "owners"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    subscription_fee = Column(Integer, nullable=False, default=300)

class Reservation(Base):
    __tablename__ = "reservations"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("owners.id"))
    price = Column(Numeric(10, 2))
    # commented = Column(String)  <- must NOT count
    renamed = Column("actual_name", String(40))

class NotATable:
    helper = Column(Integer)  # class without __tablename__ -> ignored

class Session(Base):
    __tablename__ = "sessions"
    id = Column(Integer, primary_key=True)
    warned_at = Column(DateTime)
'''

print("== parsing declarative models from source text ==")
orm = sg.orm_columns_from_source(MODELS_SRC)
check("three tables parsed", set(orm) == {"owners", "reservations", "sessions"})
check("plain column attr becomes column name", "subscription_fee" in orm["owners"])
check("explicit first-arg name wins over attr name",
      "actual_name" in orm["reservations"] and "renamed" not in orm["reservations"])
check("commented-out Column does not count", "commented" not in orm["reservations"])
check("class without __tablename__ contributes nothing",
      all("helper" not in cols for cols in orm.values()))
check("Integer maps to INTEGER", orm["owners"]["subscription_fee"] == "INTEGER")
check("Numeric keeps its precision", orm["reservations"]["price"] == "NUMERIC(10, 2)")
check("String keeps its length", orm["reservations"]["actual_name"] == "VARCHAR(40)")
check("DateTime maps to TIMESTAMP", orm["sessions"]["warned_at"] == "TIMESTAMP")

print("== verify_orm_columns: the 23 Jul PLRS-19 trap, both directions ==")
# สร้าง workspace ปลอม + live schema ปลอม — ไม่แตะ DB จริง
ws = tempfile.mkdtemp(prefix="orm_gate_")
os.makedirs(os.path.join(ws, "src"))
with open(os.path.join(ws, "src", "models.py"), "w", encoding="utf-8") as f:
    f.write(MODELS_SRC)
# ใส่ venv ปลอมที่มี models.py หลอก — ต้องถูกข้าม
os.makedirs(os.path.join(ws, ".venv", "lib"))
with open(os.path.join(ws, ".venv", "lib", "models.py"), "w", encoding="utf-8") as f:
    f.write('class X:\n    __tablename__ = "ghost"\n    boo = Column(Integer)\n')

LIVE_OK = {"owners": {"id", "name", "subscription_fee"},
           "reservations": {"id", "owner_id", "price", "actual_name"},
           "sessions": {"id", "warned_at"},
           "__required__": {}}

orig_load = sg.load_live_schema
orig_changes = sg.schema_changes_for
sg.schema_changes_for = lambda k: []
try:
    sg.load_live_schema = lambda k: LIVE_OK
    ok, report = sg.verify_orm_columns("PLRS-19", ws)
    check("all ORM columns present -> pass", ok)
    check("vendor-tree models.py is ignored (no 'ghost' table checked)", "ghost" not in report)

    live_missing = {t: set(c) for t, c in LIVE_OK.items() if t != "__required__"}
    live_missing["sessions"] = {"id"}  # live DB ไม่มี warned_at (เคส PLRS-19 เป๊ะ)
    live_missing["__required__"] = {}
    sg.load_live_schema = lambda k: live_missing
    ok, report = sg.verify_orm_columns("PLRS-19", ws)
    check("ORM column missing from live table -> FAIL", not ok)
    check("failure names table.column", "sessions.warned_at" in report)
    check("failure hands over the copy-pasteable ALTER",
          "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS warned_at TIMESTAMP;" in report)

    live_no_table = {"owners": LIVE_OK["owners"], "reservations": LIVE_OK["reservations"],
                     "__required__": {}}
    sg.load_live_schema = lambda k: live_no_table
    ok, report = sg.verify_orm_columns("PLRS-19", ws)
    check("brand-new table absent from live DB -> pass (create_all's job)", ok)
    check("new table is still mentioned for the log", "sessions" in report)

    # ทิศกลับ: contract ประกาศคอลัมน์ที่ models.py ไม่ mirror -> เตือน ไม่ block
    sg.load_live_schema = lambda k: LIVE_OK
    sg.schema_changes_for = lambda k: [
        "ALTER TABLE owners ADD COLUMN IF NOT EXISTS loyalty_tier VARCHAR;"]
    ok, report = sg.verify_orm_columns("PLRS-19", ws)
    check("contract column missing from models -> still pass (behaviour gates own it)", ok)
    check("...but the drift is named in the report", "owners.loyalty_tier" in report)
    sg.schema_changes_for = lambda k: []

    print("== fail-open: an unreachable check never blocks a deploy ==")
    sg.load_live_schema = lambda k: None
    ok, report = sg.verify_orm_columns("PLRS-19", ws)
    check("no SCHEMA_DB -> skipped, pass", ok and "skipped" in report)

    sg.load_live_schema = lambda k: LIVE_OK
    empty_ws = tempfile.mkdtemp(prefix="orm_gate_empty_")
    ok, report = sg.verify_orm_columns("PLRS-19", empty_ws)
    check("no models.py -> skipped, pass", ok and "skipped" in report)
finally:
    sg.load_live_schema = orig_load
    sg.schema_changes_for = orig_changes

print("== ADD CONSTRAINT … CHECK … NOT VALID (ONODE-12: the DB backstop had no way in) ==")
CHECK_OK = ("ALTER TABLE passes ADD CONSTRAINT passes_txn_id_not_blank "
            "CHECK (length(btrim(txn_id)) > 0) NOT VALID;")
CHECK_NO_NV = ("ALTER TABLE passes ADD CONSTRAINT passes_txn_id_not_blank "
               "CHECK (length(btrim(txn_id)) > 0);")
check("CHECK … NOT VALID is accepted", sg.validate_schema_changes([CHECK_OK]) == [])
errs = sg.validate_schema_changes([CHECK_NO_NV])
check("CHECK without NOT VALID is refused, and the reason says NOT VALID",
      len(errs) == 1 and "NOT VALID" in errs[0])
check("ADD CONSTRAINT UNIQUE stays refused (not additive-safe)",
      sg.validate_schema_changes(
          ["ALTER TABLE passes ADD CONSTRAINT passes_plate_uq UNIQUE (plate) NOT VALID;"]) != [])

print("== ADD CONSTRAINT … FOREIGN KEY … NOT VALID (ONODE-102: two gates no contract could pass) ==")
# contract.declared_keys_created demands the statement that creates a declared key; this gate had
# refused every FOREIGN KEY, so Prometheus sent the same refused save seven times until max_steps.
FK_OK = ("ALTER TABLE pass_cancellations ADD CONSTRAINT pass_cancellations_pass_id_fkey "
         "FOREIGN KEY (pass_id) REFERENCES pass_cancellation_parents(pass_id) ON DELETE CASCADE NOT VALID")
check("FOREIGN KEY … NOT VALID is accepted", sg.validate_schema_changes([FK_OK]) == [])
errs = sg.validate_schema_changes([FK_OK.replace(" NOT VALID", "")])
check("FOREIGN KEY without NOT VALID is refused, and the reason says NOT VALID",
      len(errs) == 1 and "NOT VALID" in errs[0])
from core import declared_constraints as _dc  # noqa: E402
_c = {"business_rules": ["The pass_cancellations.pass_id foreign key references "
                         "pass_cancellation_parents(pass_id) ON DELETE CASCADE."],
      "schema_changes": [FK_OK]}
check("the statement this gate accepts is the one declared_keys_created asks for",
      _dc.missing(_c, []) == [] and sg.validate_schema_changes(_c["schema_changes"]) == [])


class _FakeCursor:
    def __init__(self, present):
        self.present, self.executed, self._row = present, [], None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if sql.startswith("SELECT 1 FROM pg_constraint"):
            self._row = (1,) if params[0] in self.present else None
            return
        self.executed.append(sql)

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, present):
        self.cur = _FakeCursor(present)

    def cursor(self):
        return self.cur

    def commit(self):
        pass

    def close(self):
        pass


import types
import core.config as _cfg

_orig_env, _orig_pg = _cfg.env_value, sys.modules.get("psycopg2")
try:
    _cfg.env_value = lambda name, *a, **k: "postgresql://fake" if name == "SCHEMA_DB_ONODE" else None
    for present, label in ((set(), "first deploy"), ({"passes_txn_id_not_blank"}, "re-deploy")):
        conn = _FakeConn(present)
        sys.modules["psycopg2"] = types.SimpleNamespace(connect=lambda *a, **k: conn)
        ok, report = sg.apply_schema_changes("ONODE-12", [CHECK_OK])
        if present:
            check(f"{label}: the existing constraint is skipped, not re-added (no crash)",
                  ok and conn.cur.executed == [] and "already present: passes_txn_id_not_blank" in report)
        else:
            check(f"{label}: the constraint is executed", ok and conn.cur.executed == [CHECK_OK])
finally:
    _cfg.env_value = _orig_env
    if _orig_pg is None:
        sys.modules.pop("psycopg2", None)
    else:
        sys.modules["psycopg2"] = _orig_pg

print("== verify_code_sql: the same direction for code with no ORM (ONODE, 16 Nov 2026) ==")
# A Node repo that talks to the database in SQL text had been answered "ORM check skipped — no
# models.py in the deploy workspace" on every deploy since 2 Nov. The SQL the code will send is
# in its source; it is checked against the database as it stands after the deploy.
code_ws = tempfile.mkdtemp(prefix="code_sql_")


def put(rel, text):
    p = os.path.join(code_ws, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


REPO = '''import type { Pool } from "pg";
export function repo(pool: Pool) {
  return {
    find: (t: string) => pool.query(
      `SELECT id, plate, txn_id, status, created_at FROM passes WHERE txn_id = $1 ORDER BY id ASC LIMIT 1`, [t]),
    insert: (r: any) => pool.query(
      `INSERT INTO passes (vehicle, months, plate, price, txn_id, status)
       VALUES ($1, $2, $3, $4, $5, 'ACTIVE')
       RETURNING id, vehicle, months, plate, price, txn_id, status, created_at`, r),
    count: () => pool.query("SELECT count(*) AS n FROM passes"),
    dynamic: (table: string) => pool.query(`SELECT id FROM ${table} WHERE id = $1`),
    joined: () => pool.query(`SELECT p.id, a.nope FROM passes p JOIN payment_attempts a ON a.txn_id = p.txn_id`),
  };
}
'''
LIVE_NODE = {"passes": {"id", "vehicle", "months", "plate", "price", "txn_id", "status", "created_at"},
             "payment_attempts": {"id", "reference", "amount", "outcome", "txn_id", "created_at"},
             "__required__": {}}
put("src/passes/postgresPassesRepository.ts", REPO)
put("tests/x.test.ts", "pool.query(`SELECT nope FROM passes`);\n")
put("node_modules/pg/lib/q.js", "client.query('SELECT nope FROM nowhere');\n")
put("migrations/0001.sql.ts", "export const up = `UPDATE passes SET nope = 1`;\n")
put("src/thing.test.ts", "pool.query(`SELECT nope FROM passes`);\n")
orig_load = sg.load_live_schema
try:
    sg.load_live_schema = lambda k: LIVE_NODE
    found = sg.code_sql_statements(code_ws)
    check("the statements of the SOURCE are read — not tests, node_modules or migrations, not a run-time table",
          sorted({rel for rel, _l, _s in found}) == ["src/passes/postgresPassesRepository.ts"] and len(found) == 4)
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("every table and column the code names exists -> pass, counted",
          ok and "4 SQL statement(s) in 1 source file(s) match" in report)
    put("src/passes/postgresPassesRepository.ts", REPO.replace("txn_id, status, created_at FROM passes WHERE txn_id",
                                                              "txn_id, status, expires_at FROM passes WHERE txn_id"))
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("a column the code SELECTs that the DB lacks -> halt, with file:line and the real columns",
          not ok and "src/passes/postgresPassesRepository.ts:5 uses passes.expires_at" in report
          and "'created_at'" in report)
    put("src/passes/postgresPassesRepository.ts", REPO.replace("price, txn_id, status)", "price, txn_id, status, channel)")
        .replace("status, created_at`, r)", "status, created_at, issued_by`, r)"))
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("…an INSERT column and a RETURNING column too",
          not ok and "passes.channel" in report and "passes.issued_by" in report)
    put("src/passes/postgresPassesRepository.ts", REPO.replace("FROM passes WHERE txn_id = $1", "FROM passes WHERE gateway_ref = $1"))
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("…and a WHERE column", not ok and "passes.gateway_ref" in report)
    put("src/audit.ts", "pool.query(`UPDATE refunds SET state = 'DONE' WHERE id = $1`);\n"
                        "pool.query(`INSERT INTO passes_quarantine SELECT passes.*, now() FROM passes`);\n")
    put("src/passes/postgresPassesRepository.ts", REPO)
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("a table the DB does not have -> halt, naming the tables it does have",
          not ok and "src/audit.ts:1 uses table 'refunds'" in report
          and "src/audit.ts:2 uses table 'passes_quarantine'" in report and "'payment_attempts'" in report)
    check("a JOIN is not judged (a column's owner cannot be read from it)", "nope" not in report)
    os.remove(os.path.join(code_ws, "src", "audit.ts"))
    sg.load_live_schema = lambda k: None
    ok, report = sg.verify_code_sql("ONODE-1", code_ws)
    check("no database to read -> skipped, never a block", ok and "skipped" in report)
    sg.load_live_schema = lambda k: LIVE_NODE
    ok, report = sg.verify_code_sql("ONODE-1", tempfile.mkdtemp(prefix="code_sql_empty_"))
    check("no SQL in the source -> skipped", ok and "no SQL statement" in report)
finally:
    sg.load_live_schema = orig_load
hsrc = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents", "hermes", "agent.py"),
            encoding="utf-8").read()
check("Hermes runs it after the ORM check and halts the deploy on a gap",
      hsrc.index("verify_orm_columns(issue_key, ws)") < hsrc.index("verify_code_sql(issue_key, ws)")
      and "the merged code's SQL names schema the live QA DB does not" in hsrc)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")

# 6 Nov 2026 (ONODE-23): a UNIQUE index that cannot be created names the duplicate values
from core.schema_gate import unique_target, _unique_violation_hint  # noqa: E402
assert unique_target("CREATE UNIQUE INDEX IF NOT EXISTS passes_txn_id_unique ON passes (txn_id)") == ("passes_txn_id_unique", "passes", "txn_id")
assert unique_target("ALTER TABLE passes ADD COLUMN x int") is None
assert _unique_violation_hint(["CREATE UNIQUE INDEX i ON t (c)"], "syntax error at or near", "postgresql://nowhere") == ""
assert _unique_violation_hint(["ALTER TABLE t ADD COLUMN c int"], 'could not create unique index "i"', "postgresql://nowhere") == ""
print("  PASS unique_target / unique-violation hint (parse only; the DB lookup is best-effort)")
