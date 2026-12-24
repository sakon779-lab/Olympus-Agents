# -*- coding: utf-8 -*-
"""completion.changelog_matches_contract (24 Dec 2026, ONODE-95).

The card's changeset file is generated from its contract's schema_changes / schema_rollback. ONODE-95's
developer added a DELETE to the generated rollback by hand; gate 3 merged it and Hermes's
deploy.schema_versioned halted AFTER the merge — main red. Hephaestus's Definition of Done now asks the
same question on the branch. No git, no Docker: a temp folder stands in for the workspace.
"""
import json
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GUARD_FIRES", "0")

from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Hephaestus"
from core import migrations as mg  # noqa: E402
import agents.hephaestus.agent as heph  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    if not cond:
        FAILURES.append(name)


KEY = "ZZC-7"
CFG = {"tool": "liquibase", "changelog": "db/changelog/master.yaml", "image": "x"}
CONTRACT = {"ticket": KEY,
            "schema_changes": ["ALTER TABLE t DROP CONSTRAINT IF EXISTS t_fk;"],
            "schema_rollback": ["ALTER TABLE t ADD CONSTRAINT t_fk FOREIGN KEY (p) REFERENCES p(id);"]}

ws = tempfile.mkdtemp(prefix="zzc_")
os.makedirs(os.path.join(ws, ".olympus", "contracts"))
with open(os.path.join(ws, ".olympus", "contracts", f"{KEY}.json"), "w", encoding="utf-8") as f:
    json.dump(CONTRACT, f)
os.makedirs(os.path.join(ws, "db", "changelog"))
mg.write_card(ws, KEY, CONTRACT, CFG)

real_declared = mg.declared
mg.declared = lambda key: CFG if key == KEY else None
try:
    print("== the generated file passes; a hand-edited one is refused ==")
    changed = [f"db/changelog/cards/{KEY}.sql", "db/changelog/master.yaml", "src/x.ts"]
    check("generated changelog -> no refusal", heph._changelog_gaps(ws, KEY, changed) == "",
          heph._changelog_gaps(ws, KEY, changed))
    card = os.path.join(ws, "db", "changelog", "cards", f"{KEY}.sql")
    text = open(card, encoding="utf-8").read()
    with open(card, "w", encoding="utf-8") as f:
        f.write(text.replace("--rollback ALTER TABLE", "--rollback DELETE FROM t WHERE p NOT IN (SELECT id FROM p); ALTER TABLE"))
    out = heph._changelog_gaps(ws, KEY, changed)
    check("a DELETE added to the generated rollback -> refused, named, and the way out said",
          "completion.changelog_matches_contract" in out and "GENERATED" in out and "report_contract_gap" in out, out)
    print("== it asks only when it should ==")
    check("a branch that does not touch the changelog folder is not asked",
          heph._changelog_gaps(ws, KEY, ["src/x.ts"]) == "")
    check("a project that declares no migrations is not asked",
          heph._changelog_gaps(ws, "ZZD-1", changed) == "")
    os.remove(os.path.join(ws, ".olympus", "contracts", f"{KEY}.json"))
    check("no contract on the branch -> nothing to compare, never blocks",
          heph._changelog_gaps(ws, KEY, changed) == "")
finally:
    mg.declared = real_declared

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
