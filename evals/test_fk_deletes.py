# -*- coding: utf-8 -*-
"""A foreign key a card adds meets every DELETE of its parent table (19 Nov 2026, ONODE-72).

pass_cancellations REFERENCES passes(id) with no ON DELETE; the ONODE-17 quarantine script runs
DELETE FROM passes; the contract itself said that script must keep working. Every gate was green.

What must hold, no LLM, no network (a throwaway git repo stands in for the project's origin/main):
  1. the foreign keys a statement adds are read (CREATE TABLE / ALTER TABLE, ON DELETE seen)
  2. a DELETE of the parent in source on origin/main is found; tests and the changelog are not source
  3. the contract is refused naming file:line, unless an ON DELETE clause or an obligation that names
     the deleting file and the child table says what happens
  4. wiring: Prometheus's save runs it through the project's policy

Run: python evals/test_fk_deletes.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core import fk_deletes as fk  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:700])


ONODE72 = ("CREATE TABLE IF NOT EXISTS pass_cancellations (id serial primary key, pass_id integer NOT NULL "
           "REFERENCES passes(id), reason text NOT NULL, cancelled_at timestamptz NOT NULL DEFAULT now(), "
           "CONSTRAINT pass_cancellations_pass_id_unique UNIQUE (pass_id))")

print("== 1. the foreign keys a statement adds ==")
check("ONODE-72's CREATE TABLE: pass_cancellations → passes, no ON DELETE",
      fk.new_foreign_keys([ONODE72]) == [("pass_cancellations", "passes", False)], fk.new_foreign_keys([ONODE72]))
check("…ON DELETE CASCADE is seen",
      fk.new_foreign_keys([ONODE72.replace("REFERENCES passes(id)", "REFERENCES passes(id) ON DELETE CASCADE")])
      == [("pass_cancellations", "passes", True)])
check("…an ALTER TABLE … ADD CONSTRAINT … FOREIGN KEY … REFERENCES is read too",
      fk.new_foreign_keys(["ALTER TABLE payment_attempts ADD CONSTRAINT x FOREIGN KEY (pass_id) REFERENCES passes (id)"])
      == [("payment_attempts", "passes", False)])
check("…a statement with no REFERENCES adds none", fk.new_foreign_keys(["ALTER TABLE passes ADD COLUMN x int"]) == [])

print("\n== 2. who deletes the parent on origin/main ==")
repo = tempfile.mkdtemp(prefix="fk_eval_")
work = tempfile.mkdtemp(prefix="fk_eval_ws_")


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd or work, capture_output=True, text=True, check=True)


git("init", "-q", "--bare", repo, cwd=repo)
git("init", "-q", "-b", "main")
git("config", "user.email", "e@x")
git("config", "user.name", "e")
files = {
    "src/scripts/quarantine_blank_txn_id.ts": "await client.query(\n  `DELETE FROM passes WHERE length(btrim(txn_id)) = 0`,\n);\n",
    "src/other.ts": "db.query('DELETE FROM passes_quarantine WHERE id = $1');\n",
    "tests/onode-17.test.ts": "await db.exec('DELETE FROM passes');\n",
    "db/changelog/cards/ONODE-23.sql": "DELETE FROM passes WHERE false;\n",
    "docs/runbook.md": "2. DELETE FROM passes WHERE length(btrim(txn_id)) = 0;\n",
    ".olympus/contracts/ONODE-17.json": '{"x": "DELETE FROM passes"}\n',
    "src/commented.ts": " *   2. DELETE FROM passes WHERE length(btrim(txn_id)) = 0;\n",
}
for p, body in files.items():
    os.makedirs(os.path.dirname(os.path.join(work, p)), exist_ok=True)
    with open(os.path.join(work, p), "w", encoding="utf-8") as f:
        f.write(body)
git("add", "-A")
git("commit", "-q", "-m", "x")
git("remote", "add", "origin", repo)
git("push", "-q", "origin", "main")
git("fetch", "-q", "origin")
sites = fk.parent_deletes(work, "passes")
check("the quarantine script's DELETE FROM passes is found, with its line",
      sites == [("src/scripts/quarantine_blank_txn_id.ts", 2, "`DELETE FROM passes WHERE length(btrim(txn_id)) = 0`,")], sites)
check("…not passes_quarantine, a test, the changelog, a doc, a contract or a comment line", len(sites or []) == 1)
check("…no clone → None (could not look), never a refusal", fk.parent_deletes("", "passes") is None)

print("\n== 3. the verdict ==")
c = {"ticket": "ZZF-72", "schema_changes": [ONODE72],
     "business_rules": ["the quarantine script (ONODE-17) must keep working"]}
got = fk.problems(c, lambda t: fk.parent_deletes(work, t))
check("ONODE-72's contract is refused, naming the file:line and the two ways out",
      len(got) == 1 and "quarantine_blank_txn_id.ts (line 2)" in got[0] and "ON DELETE" in got[0], got)
c2 = dict(c, schema_changes=[ONODE72.replace("REFERENCES passes(id)", "REFERENCES passes(id) ON DELETE CASCADE")])
check("…with ON DELETE CASCADE it passes", fk.problems(c2, lambda t: fk.parent_deletes(work, t)) == [])
c3 = dict(c, edge_cases=["quarantine_blank_txn_id.ts moves the pass_cancellations row into the quarantine "
                         "before it deletes the pass"])
check("…or with an obligation naming the deleting file and the child table",
      fk.problems(c3, lambda t: fk.parent_deletes(work, t)) == [])
check("…a parent nothing deletes is no problem",
      fk.problems({"schema_changes": ["CREATE TABLE a (id int, b_id int REFERENCES lots(id))"]},
                  lambda t: fk.parent_deletes(work, t)) == [])

print("\n== 4. wiring ==")
src = open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read()
check("Prometheus's save runs it through the policy",
      '_policy_gate("contract.fk_vs_parent_deletes", _check_fk_vs_deletes' in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
