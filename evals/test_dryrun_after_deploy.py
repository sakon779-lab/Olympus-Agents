# -*- coding: utf-8 -*-
"""A contract revised AFTER its changesets ran is not refused for "already exists" (OLY-57).

ONODE-106 (29 Dec 2026): the deploy ran the card's Liquibase changesets on the QA database, then
halted on a QA-isolation claim. The revision changed one sentence of shared_state; Prometheus's
save dry-runs schema_changes against that same database first, and every try came back
"constraint pass_cancellations_pass_id_registry_fkey … already exists" — four refusals, BLOCKED.
A database that already ran the card's changesets holds its schema: the replay is skipped there.
No database: psycopg2 and the changelog read are stubbed.
"""
import os
import sys
import types

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import schema_gate as sg  # noqa: E402
from core import migrations as mg  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


FK = ("ALTER TABLE pass_cancellations ADD CONSTRAINT pass_cancellations_pass_id_registry_fkey "
      "FOREIGN KEY (pass_id) REFERENCES pass_registry(id) ON DELETE CASCADE NOT VALID")
RAN = []


class Cur:
    def execute(self, sql, *a):
        RAN.append(sql)
        if sql == FK:
            raise Exception('constraint "pass_cancellations_pass_id_registry_fkey" for relation '
                            '"pass_cancellations" already exists')


class Conn:
    def cursor(self):
        return Cur()

    def rollback(self):
        pass

    def close(self):
        pass


fake_pg = types.ModuleType("psycopg2")
fake_pg.connect = lambda *a, **k: Conn()
_real_pg = sys.modules.get("psycopg2")
_real_applied = mg.applied_in
_real_env = os.environ.get("SCHEMA_DB_ZZQ")
sys.modules["psycopg2"] = fake_pg
os.environ["SCHEMA_DB_ZZQ"] = "postgresql://qa/zzq"
try:
    SETUP = ["INSERT INTO passes (id) VALUES (1)"]
    mg.applied_in = lambda key, uris: True
    RAN.clear()
    errs = sg.dryrun_sql("ZZQ-106", [], SETUP, pre=[FK])
    check("the card's changesets already ran here -> its schema_changes are not replayed, setup still runs",
          errs == [] and FK not in RAN and SETUP[0] in RAN, (errs, RAN))
    mg.applied_in = lambda key, uris: False
    RAN.clear()
    errs = sg.dryrun_sql("ZZQ-106", [], SETUP, pre=[FK])
    check("…not run here -> replayed as before, and a real clash is still reported",
          len(errs) == 1 and "already exists" in errs[0], errs)
    mg.applied_in = lambda key, uris: None
    RAN.clear()
    errs = sg.dryrun_sql("ZZQ-106", [], SETUP, pre=[FK])
    check("…unknown (changelog unreadable) -> replayed as before", len(errs) == 1, errs)
finally:
    mg.applied_in = _real_applied
    if _real_pg is not None:
        sys.modules["psycopg2"] = _real_pg
    else:
        sys.modules.pop("psycopg2", None)
    if _real_env is None:
        os.environ.pop("SCHEMA_DB_ZZQ", None)
    else:
        os.environ["SCHEMA_DB_ZZQ"] = _real_env

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
