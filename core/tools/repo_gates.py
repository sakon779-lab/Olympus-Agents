"""Gates a target repo declares for itself, run by Olympus before an agent's work can count as done.

Why this exists (SOB2, 16 Oct 2026): GitHub branch protection is unavailable on a private repo on
the free plan, so a repo's own checks (protected spec files, an executable spec) only REPORTED on a
PR — nothing enforced them. Gate 3 could not carry them either: it only runs inside the chain, and
a card fired through MCP or the runner never passes through it. And a human review is not a gate:
PR #1 went green 35/35 and was merged by Claude with a bug the spec did not cover.

The repo, not Olympus, knows which files are its spec — so it declares them in `.olympus/gates.json`:

    {"gates": [
      {"name": "protected-paths", "run": "node scripts/check-protected-paths.mjs origin/main"},
      {"name": "answer-spec", "run": "node server/answer/spec/run-spec.mjs",
       "if_exists": "server/answer/index.mjs"}
    ]}

Every gate must exit 0. `if_exists` skips a gate until the file it checks exists. PR_TITLE is forced
empty, so a human-only override such as `[allow-protected]` can never be used by an agent.
No file → no gates (and the result says so, rather than pretending something passed).

CLI (what Claude runs before merging):  python -m core.tools.repo_gates <repo path>
"""
import json
import os
import subprocess
import sys

GATES_FILE = os.path.join(".olympus", "gates.json")
_TAIL = 1500


def load_gates(workspace: str):
    """The repo's declared gates, [] when it declares none, or raises ValueError on a broken file
    (a gates file nobody can read must fail loudly — silently skipping it is the bug we are fixing)."""
    path = os.path.join(workspace, GATES_FILE)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            gates = json.load(f).get("gates", [])
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError(f"{GATES_FILE} is unreadable: {e}")
    if not isinstance(gates, list) or not all(isinstance(g, dict) and g.get("run") for g in gates):
        raise ValueError(f"{GATES_FILE}: every gate needs a 'run' command")
    return gates


def run_repo_gates(workspace: str, timeout: int = 300) -> dict:
    """Run every declared gate in `workspace`. Returns
    {"ok": bool, "declared": bool, "results": [{"name", "status": passed|failed|skipped, "output"}]}"""
    try:
        gates = load_gates(workspace)
    except ValueError as e:
        return {"ok": False, "declared": True,
                "results": [{"name": GATES_FILE, "status": "failed", "output": str(e)}]}
    env = dict(os.environ, PR_TITLE="")   # agents never get the human override
    results = []
    for i, g in enumerate(gates):
        name = g.get("name") or f"gate-{i + 1}"
        cond = g.get("if_exists")
        if cond and not os.path.exists(os.path.join(workspace, cond)):
            results.append({"name": name, "status": "skipped", "output": f"{cond} does not exist yet"})
            continue
        try:
            r = subprocess.run(g["run"], shell=True, cwd=workspace, env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            status = "passed" if r.returncode == 0 else "failed"
        except subprocess.TimeoutExpired:
            out, status = f"timed out after {timeout}s", "failed"
        except OSError as e:
            out, status = str(e), "failed"
        results.append({"name": name, "status": status, "output": out[-_TAIL:]})
    return {"ok": all(r["status"] != "failed" for r in results), "declared": bool(gates),
            "results": results}


def format_gate_report(res: dict) -> str:
    if not res["declared"]:
        return f"(no {GATES_FILE} in this repo — no repo gates declared)"
    lines = [f"Repo gates: {'PASSED' if res['ok'] else 'FAILED'}"]
    for r in res["results"]:
        lines.append(f"- {r['name']}: {r['status']}")
        if r["status"] == "failed":
            lines.append("  " + r["output"].replace("\n", "\n  "))
    return "\n".join(lines)


if __name__ == "__main__":
    ws = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    res = run_repo_gates(ws)
    sys.stdout.reconfigure(encoding="utf-8")
    print(format_gate_report(res))
    sys.exit(0 if res["ok"] else 1)
