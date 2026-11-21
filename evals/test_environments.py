# -*- coding: utf-8 -*-
"""One deployment per kind of test: functional, security and performance never share a stack.

ONODE (4 Nov 2026): the functional suite, the red team and (once enabled) k6 all shot at :8006.
The red team breaks things on purpose and a load test measures time — neither may disturb the
parallel functional suite, and a load test's numbers are only worth something with the machine
to itself. `environments` in project.json declares the extra stacks; this eval proves who goes
where and that the exclusive (perf) run holds the machine.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hermes"
import core.environments as envs  # noqa: E402
import core.roles as roles  # noqa: E402
import core.security_probe as sp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


PROJECT = {
    "deploy": {"project": "onode_qa", "compose": "docker-compose.qa.yml", "url": "http://localhost:8006",
               "health_path": "/health", "mock_url": "http://localhost:1087"},
    "environments": {
        "security": {"project": "onode_sec", "url": "http://localhost:8016/", "mock_url": "http://localhost:1097",
                     "db_url": "postgresql://onode:onode@127.0.0.1:5452/onode",
                     "env": {"APP_PORT": "8016", "DB_PORT": "5452", "MOCK_PORT": "1097", "BREAKER_THRESHOLD": "5"}},
        "perf": {"project": "onode_perf", "url": "http://localhost:8026", "exclusive": True,
                 "env": {"APP_PORT": "8026", "DB_PORT": "5462", "MOCK_PORT": "1107"}},
    },
}
orig_declared = roles.declared_project
roles.declared_project = lambda key: PROJECT
try:
    print("== 1. the declaration ==")
    e = envs.environments("ONODE-1")
    check("security and perf are read, urls normalised", set(e) == {"security", "perf"} and e["security"]["url"] == "http://localhost:8016")
    for name, bad in (("an unknown kind", {"chaos": {"project": "x", "url": "http://localhost:1"}}),
                      ("a missing url", {"perf": {"project": "x"}}),
                      ("an unknown key", {"perf": {"project": "x", "url": "http://localhost:1", "port": 1}})):
        saved = PROJECT["environments"]
        PROJECT["environments"] = bad
        try:
            envs.environments("ONODE-1")
            check(f"{name} → ValueError", False)
        except ValueError:
            check(f"{name} → ValueError", True)
        PROJECT["environments"] = saved

    print("\n== 2. the red team attacks the SECURITY stack, never the functional one ==")
    t = sp.targets_for("ONODE-1")
    check("Ares's target = the security environment, its own mock and database",
          t == {"base": "http://localhost:8016", "mock": "http://localhost:1097",
                "db": "postgresql://onode:onode@127.0.0.1:5452/onode"}, t)
    saved = PROJECT.pop("environments")
    check("no environments declared → the QA deploy as before", sp.targets_for("ONODE-1")["base"] == "http://localhost:8006")
    PROJECT["environments"] = saved

    print("\n== 3. Hermes deploys the same code to every declared environment ==")
    calls = []
    orig_up, orig_healthy = envs._up, envs._healthy
    import core.schema_gate as sg  # noqa: E402
    orig_apply = sg.apply_schema_changes
    orig_hist = envs._schema_history
    envs._schema_history = lambda key: ["CREATE TABLE IF NOT EXISTS passes (id serial)"]
    envs._up = lambda ws, compose, e: calls.append(("up", e["project"], e.get("env", {}).get("APP_PORT"))) or (True, "")
    envs._healthy = lambda url, timeout_s=150: calls.append(("health", url)) or True
    applied = []
    sg.apply_schema_changes = lambda key, stmts, breaking=None, uri=None: (
        calls.append(("schema", uri)) or applied.append(list(stmts)) or (True, "applied"))
    try:
        lines = envs.deploy_all("ONODE-1", "ws", "docker-compose.qa.yml", "/health", ["ALTER TABLE x ADD COLUMN IF NOT EXISTS y int"])
    finally:
        envs._up, envs._healthy, sg.apply_schema_changes = orig_up, orig_healthy, orig_apply
        envs._schema_history = orig_hist
    check("a new environment's empty database gets the delivered history FIRST, then this card's",
          applied and applied[0] == ["CREATE TABLE IF NOT EXISTS passes (id serial)",
                                     "ALTER TABLE x ADD COLUMN IF NOT EXISTS y int"], applied)
    check("each environment: compose up with its own ports, health, schema to ITS database",
          ("up", "onode_sec", "8016") in calls and ("up", "onode_perf", "8026") in calls
          and ("health", "http://localhost:8016/health") in calls
          and ("schema", "postgresql://onode:onode@127.0.0.1:5452/onode") in calls, calls)
    check("one report line per environment", len(lines) == 2 and all(line.startswith("✅") for line in lines), lines)

    print("\n== 3b. a `fresh` environment starts from an empty database on every deploy (8 Nov 2026) ==")
    calls = []
    orig = (envs._up, envs._healthy, envs._down_volumes, sg.apply_schema_changes, envs._schema_history)
    envs._schema_history = lambda key: []
    envs._up = lambda ws, compose, e: calls.append(("up", e["project"])) or (True, "")
    envs._down_volumes = lambda ws, compose, e: calls.append(("down -v", e["project"])) or (True, "")
    envs._healthy = lambda url, timeout_s=150: True
    PROJECT["environments"]["security"]["fresh"] = True
    try:
        lines = envs.deploy_all("ONODE-1", "ws", "docker-compose.qa.yml", "/health", [])
        check("security (fresh) is wiped BEFORE it comes up; perf (not fresh) is not",
              calls.index(("down -v", "onode_sec")) < calls.index(("up", "onode_sec"))
              and ("down -v", "onode_perf") not in calls, calls)
        check("…and the report says so", any("onode_sec" in ln and "fresh" in ln for ln in lines), lines)
        calls.clear()
        PROJECT["environments"]["security"]["project"] = PROJECT["deploy"]["project"]
        lines = envs.deploy_all("ONODE-1", "ws", "docker-compose.qa.yml", "/health", [])
        check("`fresh` never wipes the functional QA project, whatever the file says",
              not any(c[0] == "down -v" for c in calls) and any("fresh refused" in ln for ln in lines), (calls, lines))
    finally:
        PROJECT["environments"]["security"]["project"] = "onode_sec"
        PROJECT["environments"]["security"].pop("fresh", None)
        envs._up, envs._healthy, envs._down_volumes, sg.apply_schema_changes, envs._schema_history = orig

    print("\n== 3c. a replayed statement keeps the justification its own card gave (ONODE-23, 9 Nov 2026) ==")
    seen = []
    orig = (envs._up, envs._healthy, envs._down_volumes, sg.apply_schema_changes, envs._schema_history,
            envs._breaking_history)
    envs._schema_history = lambda key: ["ALTER TABLE payment_attempts DROP CONSTRAINT IF EXISTS outcome_check"]
    envs._breaking_history = lambda key: ["ONODE-31: the outcome CHECK is widened to add MISMATCH"]
    envs._up = lambda ws, compose, e: (True, "")
    envs._down_volumes = lambda ws, compose, e: (True, "")
    envs._healthy = lambda url, timeout_s=150: True
    sg.apply_schema_changes = lambda key, stmts, breaking=None, uri=None: seen.append(list(breaking or [])) or (True, "ok")
    try:
        envs.deploy_all("ONODE-23", "ws", "docker-compose.qa.yml", "/health",
                        ["CREATE UNIQUE INDEX IF NOT EXISTS passes_txn_id_unique ON passes (txn_id)"], None)
        check("the history's breaking_changes ride along with the history",
              seen and all("ONODE-31: the outcome CHECK is widened to add MISMATCH" in b for b in seen), seen)
        from core.schema_gate import validate_schema_changes
        drop = ["ALTER TABLE payment_attempts DROP CONSTRAINT IF EXISTS outcome_check"]
        check("…and with them the replayed DROP CONSTRAINT passes the gate it failed",
              validate_schema_changes(drop, seen[0]) == [] and validate_schema_changes(drop, None) != [])
    finally:
        (envs._up, envs._healthy, envs._down_volumes, sg.apply_schema_changes, envs._schema_history,
         envs._breaking_history) = orig

    print("\n== 4. the exclusive (perf) run holds the machine ==")
    with envs.exclusive("perf", wait_s=1) as held:
        check("the first exclusive run gets the machine", held)
        with envs.exclusive("perf", wait_s=0) as second:
            check("a second exclusive run cannot have it at the same time", not second)
    check("released afterwards", envs.wait_for_exclusive(wait_s=1) == "")

    print("\n== 5. k6 measures the PERF stack ==")
    settings.CURRENT_AGENT_NAME = "Artemis"
    import agents.artemis.agent as art  # noqa: E402
    import core.perf_budget as pb  # noqa: E402
    import tempfile  # noqa: E402
    from core.agent_context import set_issue_key  # noqa: E402
    seen = {}
    # run_k6 keeps every run (core/perf_results): this fake one must reach no real ledger — until 21
    # Nov 2026 each eval run wrote an ONODE-1 "X.k6.js" row into Postgres perf_runs and the KB
    os.environ["PERF_RESULTS_DIR"] = tempfile.mkdtemp(prefix="perf_env_eval_")
    os.environ["PERF_RESULTS_STORES"] = "0"
    orig_run, orig_contract = pb.run, art._load_contract_for
    def _fake_run(path, base, timeout_s=900, mock_url=None):
        seen.update(base=base, mock=mock_url)
        return {"ok": True, "rc": 0, "thresholds": {}, "output": ""}
    pb.run = _fake_run
    art._load_contract_for = lambda key: {}
    set_issue_key("ONODE-1")
    try:
        with tempfile.TemporaryDirectory() as d:
            sp_path = os.path.join(d, "X.k6.js")
            open(sp_path, "w").write("export default function () {}")
            art.run_k6(sp_path)
    finally:
        pb.run, art._load_contract_for = orig_run, orig_contract
        set_issue_key(None)
    check("run_k6 targets environments.perf, not the functional deploy", seen.get("base") == "http://localhost:8026", seen)
finally:
    roles.declared_project = orig_declared

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
