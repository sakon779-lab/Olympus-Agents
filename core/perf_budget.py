# -*- coding: utf-8 -*-
"""Performance budgets — a contract's `performance` section, proven by k6 against the QA stack.

A card that asks for speed ("POST /passes answers in 300 ms at 10 concurrent users") gets a
`performance` list in its design contract:

    "performance": [{"endpoint": "POST /passes", "vus": 10, "duration": "30s",
                     "p95_ms": 300, "max_error_rate": 0.01}]

Prometheus's save refuses a malformed entry (`validate`). Artemis gets `brief(...)` in his first
message, writes ONE k6 script per card (`tests/<service>/perf/<KEY>.k6.js`) whose thresholds are
the budgets verbatim, and runs it with `run_k6` — k6's own threshold verdict is the pass/fail, so
nobody reads a latency number and decides. `completion.perf_budget` refuses publishing until a run
of a script that carries EVERY budget has passed in this round (`script_problems` is that check).

No `performance` section = nothing here applies; most cards have none and should not.
"""
import json
import os
import re
import subprocess
import tempfile
from typing import Dict, List, Optional

_ENDPOINT_RE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE)\s+/\S*$")
_DURATION_RE = re.compile(r"^\d+(ms|s|m)$")
K6_BIN = os.getenv("K6_BIN", r"D:\Tools\k6\k6.exe")


def budgets(contract: Optional[dict]) -> List[Dict]:
    """The contract's performance budgets, normalised; [] when it declares none."""
    rows = (contract or {}).get("performance") or []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            out.append({"endpoint": str(r.get("endpoint", "")).strip(),
                        "vus": r.get("vus", 10), "duration": str(r.get("duration", "30s")),
                        "p95_ms": r.get("p95_ms"), "max_error_rate": r.get("max_error_rate", 0.01)})
    return out


def is_measurement_card(contract: Optional[dict]) -> bool:
    """A card that only MEASURES what other cards delivered (20 Nov 2026): it declares performance
    budgets and nothing to build — no file to touch, no schema change, no acceptance obligation of
    its own, no other card's tests to amend. Its whole deliverable is a k6 script and a passing run.

    Before, such a card had no path through the chain: no acceptance id meant "no QA work", so the
    deploy step ran the regression and k6 never ran; the developer was asked to implement a card
    with nothing to implement. ONE definition for the chain and Artemis's no-CSV guard."""
    if not isinstance(contract, dict) or not budgets(contract):
        return False
    if any(str(f).strip() for f in contract.get("files_to_touch") or []):
        return False
    if contract.get("schema_changes"):
        return False
    try:
        from core.amend_scope import cross_cards
        from core.test_obligations import obligations
        if cross_cards(contract) or any(o.acceptance for o in obligations(contract)):
            return False
    except Exception:  # noqa: BLE001 — unknown = not this kind of card; the normal path runs
        return False
    return True


def validate(contract: Optional[dict]) -> List[str]:
    """Save-time check of the `performance` section (Prometheus)."""
    rows = (contract or {}).get("performance")
    if rows is None:
        return []
    if not isinstance(rows, list):
        return ["`performance` must be a list of budgets."]
    errors = []
    declared = {f"{e.get('method', '').upper()} {e.get('path', '')}"
                for e in (contract or {}).get("endpoints") or [] if isinstance(e, dict)}
    for i, r in enumerate(rows, 1):
        where = f"performance[{i}]"
        if not isinstance(r, dict):
            errors.append(f"{where} must be an object.")
            continue
        ep = str(r.get("endpoint", "")).strip()
        if not _ENDPOINT_RE.match(ep):
            errors.append(f"{where}.endpoint must read 'METHOD /path' (got {ep!r}).")
        elif declared and ep not in declared:
            errors.append(f"{where}.endpoint {ep!r} is not one of this contract's endpoints "
                          f"{sorted(declared)} — a budget is for something this card delivers.")
        p95 = r.get("p95_ms")
        if not isinstance(p95, (int, float)) or isinstance(p95, bool) or p95 <= 0:
            errors.append(f"{where}.p95_ms must be a positive number of milliseconds.")
        er = r.get("max_error_rate", 0.01)
        if not isinstance(er, (int, float)) or isinstance(er, bool) or not 0 <= er < 1:
            errors.append(f"{where}.max_error_rate must be a fraction in [0, 1) (0.01 = 1%).")
        vus = r.get("vus", 10)
        if not isinstance(vus, int) or isinstance(vus, bool) or not 1 <= vus <= 200:
            errors.append(f"{where}.vus must be an integer 1..200 — this is a QA stack on one "
                          f"machine, not a load-test farm.")
        if not _DURATION_RE.match(str(r.get("duration", "30s"))):
            errors.append(f"{where}.duration must look like '30s', '2m' or '500ms'.")
        tr = r.get("target_rps")
        if tr is not None and (not isinstance(tr, (int, float)) or isinstance(tr, bool) or tr <= 0):
            errors.append(f"{where}.target_rps (optional) must be a positive number of requests per second — "
                          f"the traffic the business expects this endpoint to carry.")
    return errors


def _tag(endpoint: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", endpoint.lower()).strip("_")


def brief(contract: Optional[dict], key: str, service: str) -> str:
    """What Artemis reads in his first message when the card carries budgets."""
    rows = budgets(contract)
    if not rows:
        return ""
    lines = []
    for b in rows:
        t = _tag(b["endpoint"])
        lines.append(f"  - {b['endpoint']}: {b['vus']} VUs for {b['duration']} — "
                     f"'http_req_duration{{name:{t}}}': ['p(95)<{b['p95_ms']}'], "
                     f"'http_req_failed{{name:{t}}}': ['rate<{b['max_error_rate']}']")
    return (f"\n\n⚡ PERFORMANCE BUDGETS ({len(rows)}) — this card's contract declares them, so it is "
            f"not delivered until k6 proves them on the deployed QA stack:\n" + "\n".join(lines) +
            f"\nWrite ONE k6 script: tests/{service}/perf/{key}.k6.js (ES module, `import http from "
            f"'k6/http'`). Read the target from `__ENV.BASE_URL`; tag every request with "
            f"`{{ tags: {{ name: '<tag above>' }} }}` (requests that only prepare data, in `setup()`, carry no "
            f"such tag and count for no budget); the stack's MockServer is `__ENV.MOCK_URL` when a seed "
            f"needs a dependency stubbed; put EXACTLY the thresholds above in "
            f"`export const options = {{ scenarios / thresholds }}` (one scenario per budget with "
            f"its vus and duration, NAMED by the budget's tag above and running its request through `exec` — "
            f"the nightly load profiles (stress/load/endurance/spike, core/perf_profiles) drive that scenario's "
            f"exec function at a fixed rate, so the request must live in a named exported function, not in "
            f"`default`). Seed and clean up like any test (unique plates, keyed on "
            f"__VU/__ITER, AND unique per RUN — the script is re-run nightly against the same database, so "
            f"a txn_id or plate fixed per VU is taken the second time: build them from a run stamp made "
            f"in setup(), e.g. `const run = Date.now().toString(36)`). There is no DELETE endpoint to "
            f"clean up with. A scenario that has nothing to measure must `fail()` (import from 'k6'), "
            f"never return quietly: a budget that saw 0 requests is NOT held. Then call run_k6(script_path). k6's threshold verdict is the result — "
            f"never loosen a threshold to make it pass; a budget the system cannot meet is a "
            f"finding to report.")


def script_problems(script_text: str, contract: Optional[dict]) -> List[str]:
    """Does the script carry every budget verbatim? (the perf twin of spec fidelity)"""
    problems = []
    for b in budgets(contract):
        t = _tag(b["endpoint"])
        if f"p(95)<{b['p95_ms']}" not in script_text.replace(" ", ""):
            problems.append(f"{b['endpoint']}: threshold 'p(95)<{b['p95_ms']}' is missing — the "
                            f"contract's budget, verbatim")
        if f"rate<{b['max_error_rate']}" not in script_text.replace(" ", ""):
            problems.append(f"{b['endpoint']}: threshold 'rate<{b['max_error_rate']}' is missing")
        if t not in script_text:
            problems.append(f"{b['endpoint']}: no request is tagged name '{t}', so its threshold "
                            f"measures nothing")
    return problems


def run(script_path: str, base_url: str, timeout_s: int = 900, mock_url: Optional[str] = None) -> Dict:
    """Run k6; return {"ok", "thresholds": {metric: {expr: ok}}, "output"}. ok = k6's verdict."""
    summary = os.path.join(tempfile.mkdtemp(prefix="k6_"), "summary.json")
    try:
        r = subprocess.run([K6_BIN, "run", "--quiet", "--summary-export", summary,
                            "-e", f"BASE_URL={base_url.rstrip('/')}"]
                           + (["-e", f"MOCK_URL={mock_url.rstrip('/')}"] if mock_url else []) + [script_path],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s)
    except FileNotFoundError:
        return {"ok": False, "thresholds": {}, "output": f"k6 not found at {K6_BIN} (set K6_BIN)"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "thresholds": {}, "output": f"k6 did not finish in {timeout_s}s"}
    th, metrics = {}, {}
    try:
        with open(summary, encoding="utf-8") as f:
            data = json.load(f)
        for metric, m in (data.get("metrics") or {}).items():
            if isinstance(m, dict) and m.get("thresholds"):
                # summary-export: {"p(95)<300": false} where the value is "threshold CROSSED"
                th[metric] = {expr: not crossed for expr, crossed in m["thresholds"].items()}
            if isinstance(m, dict):
                # the measured numbers themselves (p(95), avg, rate, count …) — what a trend is made of
                nums = {k: v for k, v in m.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
                if nums:
                    metrics[metric] = nums
    except (OSError, ValueError):
        pass
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    # k6 exits 99 when a threshold fails; any other non-zero is a script/setup error
    ok = r.returncode == 0 and bool(th) and all(v for t in th.values() for v in t.values())
    return {"ok": ok, "rc": r.returncode, "thresholds": th, "metrics": metrics, "output": out[-3000:]}
