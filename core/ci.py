"""The regression of record — run by whatever CI the project uses, or by Olympus itself.

A project declares it in `.olympus/project.json`, like its stack:

    "ci": {"kind": "jenkins",        "regression": "Olympus-ONODE-Regression"}
    "ci": {"kind": "github-actions", "regression": "regression.yml"}   # a workflow in the QA repo
    "ci": {"kind": "none"}                                             # Olympus runs it, no LLM

What every kind gives is the same three things: a run anyone can start again without an agent
(no tokens), a page or report a person can read, and the verdicts in the KB (TestRun →
TestCase.last_status) through ONE writer, tools/sync_test_results — whatever the stack (Robot
output.xml, Playwright JSON, any JUnit XML) and whatever the CI.

Why not "just Jenkins" (3 Nov 2026): the Robot suites ended on a Jenkins job; Playwright got one
the same day. A team on GitHub Actions or with no CI at all must get the same three things, so
Jenkins is one adapter, not the design.

A CI the QA environment cannot reach is the trap: a cloud runner cannot call this machine's
localhost:8006. github-actions here assumes a self-hosted runner on the machine that runs the
QA stack (or a QA environment the cloud can reach).
"""
import glob
import os
import subprocess
from typing import Dict

KINDS = ("jenkins", "github-actions", "none")


def ci_for(issue_key: str) -> Dict:
    """The project's declared `ci` ({"kind": "none"} when it declares nothing — a project with no
    CI still gets a regression of record, run by Olympus). Unknown kinds are loud."""
    from core.roles import declared_project
    ci = declared_project(issue_key).get("ci") or {}
    if not isinstance(ci, dict):
        raise ValueError(f"{issue_key}: .olympus/project.json \"ci\" must be an object")
    kind = str(ci.get("kind") or "none").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"{issue_key}: ci.kind '{kind}' is not one of {KINDS}")
    return dict(ci, kind=kind)


def run_regression(issue_key: str) -> str:
    """Start (or, for kind none, run) the project's regression. Returns a one-paragraph report."""
    ci = ci_for(issue_key)
    kind, target = ci["kind"], ci.get("regression")
    if kind == "jenkins":
        if not target:
            raise ValueError(f"{issue_key}: ci.kind jenkins needs ci.regression = the job's name")
        from tools.trigger_jenkins import queue
        status = queue(target, ci.get("token"))
        return (f"jenkins: {target} queued (HTTP {status}) — the build publishes JUnit, archives "
                f"its reports and pushes the verdicts into the KB itself")
    if kind == "github-actions":
        if not target:
            raise ValueError(f"{issue_key}: ci.kind github-actions needs ci.regression = the workflow file")
        repo = _qa_repo_slug()
        _run(["gh", "workflow", "run", target, "-R", repo, "--ref", ci.get("ref", "main")])
        return (f"github-actions: {target} dispatched on {repo} — when it finishes, "
                f"`python -m tools.run_regression {issue_key} --collect` pulls its report "
                f"artifact into the KB")
    return _run_locally(issue_key)


def collect(issue_key: str) -> str:
    """github-actions: download the newest finished run's artifacts and ingest every report.
    (Jenkins and kind none push their own; a cloud CI cannot reach the KB, so Olympus pulls.)"""
    ci = ci_for(issue_key)
    if ci["kind"] != "github-actions":
        return f"{ci['kind']}: results are pushed by the run itself — nothing to collect"
    import json
    import tempfile
    repo = _qa_repo_slug()
    runs = json.loads(_run(["gh", "run", "list", "-R", repo, "--workflow", ci["regression"],
                            "--status", "completed", "--limit", "1", "--json", "databaseId,url"]))
    if not runs:
        return f"github-actions: no finished run of {ci['regression']} yet"
    run_id, url = runs[0]["databaseId"], runs[0]["url"]
    out = tempfile.mkdtemp(prefix="olympus_ci_")
    _run(["gh", "run", "download", str(run_id), "-R", repo, "-D", out])
    return _ingest(out, source="github-actions", build=run_id, log_url=url)


# ─────────────────────────────────────────────────────────────── kind: none — Olympus runs it
def _run_locally(issue_key: str, all_gates: bool = True) -> str:
    """The QA repo's declared gates (.olympus/gates.json), in Olympus's OWN clone at origin/main —
    never an agent's workspace — then every report the run wrote into the KB. No LLM."""
    import time
    from core.config import settings
    from core.tools.repo_gates import format_gate_report, run_repo_gates
    ws = os.path.join(settings.BASE_WORKSPACE_DIR, f"{settings._repo_name(settings.QA_REPO_URL)}_Regression")
    if not os.path.isdir(os.path.join(ws, ".git")):
        from core.tools.git_ops import _get_auth_url
        os.makedirs(ws, exist_ok=True)
        _run(["git", "clone", "--quiet", _get_auth_url(settings.QA_REPO_URL), ws], timeout=600)
    from core.tools.git_ops import fetch_origin
    if not fetch_origin(ws, "main"):
        raise RuntimeError("git fetch origin main: origin did not answer (after retries)")
    _run(["git", "-C", ws, "checkout", "--quiet", "-B", "main", "origin/main"])
    if os.path.isfile(os.path.join(ws, "package.json")):
        _run(["npm", "ci", "--no-audit", "--no-fund"], cwd=ws, timeout=600, shell=os.name == "nt")
    started = time.time()
    res = run_repo_gates(ws, timeout=1800, all_gates=all_gates)
    report = format_gate_report(res)
    # the whole failure list (the gate's text is truncated) and, when one response field explains
    # every failure, the SAME CHANGE line — the chain reads both (a2a.choreography.on_deploy_done)
    try:
        from core.amend_scope import failures_section
        from core.tools.apollo_client import get_design_contract
        from core.amend_scope import card_added_source
        _c = get_design_contract(issue_key) if issue_key else None
        report += failures_section(ws, started, _c, card_added_source(issue_key) if _c else None)
    except Exception as e:  # noqa: BLE001 — the verdict stands without the list
        report += f"\n⚠️ failing tests not listed: {e}"
    return report + "\n" + _ingest(os.path.join(ws, "results"), source="olympus", since=started)


# ─────────────────────────────────────────────────────────────── shared
def regression_now(issue_key: str) -> str:
    """The QA repo's gates on origin/main in Olympus's own clone, no LLM — for a card whose
    contract gives QA nothing to automate (every obligation in the unit layer): its deploy still
    has to prove nothing else broke. Device suites (when_changed) are left to the regression of
    record; this run is the API regression only."""
    return _run_locally(issue_key, all_gates=False)


def _ingest(folder: str, source: str, build=None, log_url=None, since: float = 0.0) -> str:
    """Every run report under `folder` (Playwright JSON, Robot output.xml, JUnit XML) → the KB.
    A Playwright run writes JSON AND JUnit of the same tests — the JSON is taken, its JUnit twin
    skipped, so one run is not stored twice."""
    from tools.sync_test_results import sync_any_results
    found = [p for p in glob.glob(os.path.join(folder, "**", "*.*"), recursive=True)
             if p.lower().endswith((".json", ".xml")) and os.path.getmtime(p) >= since]
    jsons = {os.path.splitext(os.path.basename(p))[0] for p in found if p.lower().endswith(".json")}
    lines = []
    for p in sorted(found):
        stem = os.path.splitext(os.path.basename(p))[0]
        if p.lower().endswith(".xml") and stem.endswith("-junit") and stem[:-len("-junit")] in jsons:
            continue
        if p.lower().endswith(".xml") and os.path.basename(p) not in ("output.xml",) and "junit" not in p.lower():
            continue
        r = sync_any_results(p, source=source, build_number=build, log_url=log_url)
        lines.append(f"🕸️ {os.path.relpath(p, folder)}: " + (
            str(r.get("status")) if r.get("success") else f"⚠️ {str(r.get('error'))[:160]}"))
    return "\n".join(lines) if lines else f"⚠️ no run report found under {folder}"


def _qa_repo_slug() -> str:
    from core.config import settings
    url = settings.QA_REPO_URL.rstrip("/").removesuffix(".git")
    return "/".join(url.split("/")[-2:])


def _run(cmd, cwd=None, timeout=300, shell=False) -> str:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, shell=shell, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        from core.tools.git_ops import _redact
        raise RuntimeError(f"{cmd[0]} {' '.join(map(str, cmd[1:3]))}: "
                           f"{_redact((r.stderr or r.stdout).strip())[:300]}")
    return r.stdout
