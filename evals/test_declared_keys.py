# -*- coding: utf-8 -*-
"""A foreign key the rules declare is created by some schema statement (26 Dec 2026, OLY-47).

ONODE-95 (and ONODE-74 before it) declared "pass_cancellations.pass_id … references
passes_quarantine(id) with ON DELETE CASCADE", and its schema_changes held only the DROP of the old
key. It merged, deployed and went Done; gate 3's LLM reviewer saw the gap in 1 replay of 3. Over all
96 delivered contracts the check names exactly ONODE-74 and ONODE-95.

No LLM, no git: the delivered schema is handed in.   Run: python evals/test_declared_keys.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core import declared_constraints as dc  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    if not cond:
        FAILURES.append(name)


ONODE95 = {
    "ticket": "ONODE-95",
    "summary": "Give pass_cancellations a real foreign key to passes_quarantine(id) with ON DELETE CASCADE.",
    "business_rules": [
        "The pass_cancellations.pass_id foreign key must exist and must reference passes_quarantine(id) with "
        "ON DELETE CASCADE — the shape ONODE-74 B2/B4 declared but db/changelog/cards/ONODE-74.sql never created.",
        "The schema change has a rollback that WORKS: the rollback re-adds the pass_cancellations_pass_id_fkey "
        "constraint as FOREIGN KEY (pass_id) REFERENCES passes(id) NOT VALID.",
    ],
    "schema_changes": ["ALTER TABLE pass_cancellations DROP CONSTRAINT IF EXISTS pass_cancellations_pass_id_fkey"],
    "schema_rollback": ["ALTER TABLE pass_cancellations ADD CONSTRAINT pass_cancellations_pass_id_fkey "
                        "FOREIGN KEY (pass_id) REFERENCES passes(id) NOT VALID"],
}

print("== 1. what the rules declare ==")
d = dc.declared(ONODE95)
check("the key the rule requires, with its ON DELETE action",
      any(f["table"] == "passes_quarantine" and f["column"] == "id" and f["on_delete"] == "CASCADE" for f in d), d)
check("the rollback's key is read too (and is satisfied by schema_rollback)",
      any(f["table"] == "passes" for f in d), d)
check("a sentence that says a key is NOT there declares nothing",
      dc.declared({"business_rules": ["There is no foreign key that references passes(id) any more."]}) == [])
check("prose without table(col) is not read", dc.declared({"business_rules": ["add the FK to the quarantine table"]}) == [])

print("== 2. ONODE-95 as it shipped ==")
p = dc.missing(ONODE95, [])
check("the missing key is named, with the rule's words", len(p) == 1 and "passes_quarantine(id) ON DELETE CASCADE" in p[0]
      and "business_rules[1]" in p[0], p)
fixed = dict(ONODE95, schema_changes=ONODE95["schema_changes"] + [
    "ALTER TABLE pass_cancellations ADD CONSTRAINT pass_cancellations_pass_id_fkey FOREIGN KEY (pass_id) "
    "REFERENCES passes_quarantine(id) ON DELETE CASCADE"])
check("the statement added -> nothing missing", dc.missing(fixed, []) == [], dc.missing(fixed, []))
no_cascade = dict(ONODE95, schema_changes=ONODE95["schema_changes"] + [
    "ALTER TABLE pass_cancellations ADD CONSTRAINT k FOREIGN KEY (pass_id) REFERENCES passes_quarantine(id)"])
check("the key without the ON DELETE the rule names -> still missing", len(dc.missing(no_cascade, [])) == 1)
check("a key the delivered schema already creates is not this card's to create",
      dc.missing(ONODE95, ["ALTER TABLE pass_cancellations ADD CONSTRAINT k FOREIGN KEY (pass_id) "
                           "REFERENCES passes_quarantine (id) ON DELETE CASCADE;"]) == [])
check("a contract that declares no key is not judged", dc.missing({"business_rules": ["price is 500"]}, []) == [])

print("== 3. wired ==")
src_p = open(os.path.join(ROOT, "agents", "prometheus", "agent.py"), encoding="utf-8").read()
src_t = open(os.path.join(ROOT, "agents", "themis", "agent.py"), encoding="utf-8").read()
check("Prometheus's save runs it under the policy", '_policy_gate("contract.declared_keys_created", _fk_problems' in src_p)
check("Themis gate 1 re-checks it", "gaps += _fk_problems(contract)" in src_t)
from core.guardrails import REGISTRY  # noqa: E402
check("registered", "contract.declared_keys_created" in REGISTRY and "review.declared_keys_created" in REGISTRY)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
