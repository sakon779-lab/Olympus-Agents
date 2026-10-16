"""No-LLM eval: a repo's declared gates (.olympus/gates.json) decide, and an agent cannot override them.

    python evals/test_repo_gates.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.tools.repo_gates import format_gate_report, run_repo_gates  # noqa: E402

PY = f'"{sys.executable}"'
failures = []


def check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)


def repo(gates=None, raw=None, files=()):
    ws = tempfile.mkdtemp()
    for f in files:
        open(os.path.join(ws, f), "w").close()
    if gates is not None or raw is not None:
        os.makedirs(os.path.join(ws, ".olympus"))
        with open(os.path.join(ws, ".olympus", "gates.json"), "w", encoding="utf-8") as fh:
            fh.write(raw if raw is not None else json.dumps({"gates": gates}))
    return ws


res = run_repo_gates(repo())
check("no gates file -> ok, but says nothing was declared", res["ok"] and not res["declared"]
      and "no .olympus" in format_gate_report(res).replace("\\", "/"))

res = run_repo_gates(repo([{"name": "green", "run": f"{PY} -c \"print('fine')\""}]))
check("a passing gate passes", res["ok"] and res["results"][0]["status"] == "passed")

res = run_repo_gates(repo([{"name": "green", "run": f"{PY} -c \"pass\""},
                           {"name": "spec", "run": f"{PY} -c \"import sys; print('2 fail'); sys.exit(1)\""}]))
check("one failing gate fails the whole run", not res["ok"])
check("the report names the failing gate and its output",
      "spec: failed" in format_gate_report(res) and "2 fail" in format_gate_report(res))

res = run_repo_gates(repo([{"name": "answer-spec", "run": f"{PY} -c \"import sys; sys.exit(1)\"",
                            "if_exists": "index.mjs"}]))
check("if_exists skips a gate whose target does not exist yet",
      res["ok"] and res["results"][0]["status"] == "skipped")
res = run_repo_gates(repo([{"name": "answer-spec", "run": f"{PY} -c \"import sys; sys.exit(1)\"",
                            "if_exists": "index.mjs"}], files=["index.mjs"]))
check("...and runs it once the target exists", not res["ok"])

os.environ["PR_TITLE"] = "fix [allow-protected]"
res = run_repo_gates(repo([{"name": "override", "run":
                            f"{PY} -c \"import os, sys; sys.exit(1 if 'allow-protected' in os.environ.get('PR_TITLE','') else 0)\""}]))
check("PR_TITLE is forced empty: an agent cannot use the human [allow-protected] override", res["ok"])
del os.environ["PR_TITLE"]

res = run_repo_gates(repo(raw="{not json"))
check("an unreadable gates file FAILS loudly instead of being skipped", not res["ok"] and res["declared"])
res = run_repo_gates(repo(gates=[{"name": "no-run"}]))
check("a gate without a 'run' command fails the file", not res["ok"])

print("\n✅ all checks passed" if not failures else f"\n❌ {len(failures)} failed")
sys.exit(1 if failures else 0)
