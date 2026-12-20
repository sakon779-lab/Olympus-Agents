"""Hermes — the Deploy agent (messenger / delivery).

Unlike the reasoning agents, Hermes is a DETERMINISTIC pipeline (no LLM): on demand
it deploys the merged main of the dev repo to an isolated QA environment and signals
Artemis. This decouples "what is deployed" from Hephaestus's live dev workspace.

Pipeline: sync workspace to origin/main -> bring up the QA docker stack (payment_qa,
:8001) -> health-check -> record a deploy signal in Apollo's KB for Artemis's gate.
"""
import os
import re
from core.ticket_key import TICKET_KEY
import sys
import json
from urllib.parse import urljoin
import time
import subprocess
import logging
from datetime import datetime
import core.network_fix
from core.network_fix import make_session

try:
    sys.stdout.reconfigure(encoding='utf-8')  # DualLogger writes to a cp1252 console otherwise
except Exception:
    pass

from core.config import settings
from core.utils import DualLogger, agent_log_path

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Hermes] %(message)s')
logger = logging.getLogger("Hermes")

QA_COMPOSE_DEFAULT = "docker-compose.qa.yml"
QA_HEALTH_PATH = "/openapi.json"  # FastAPI serves this → 200 when the app is up

# Per-project QA deploy target, keyed by the Jira key PREFIX (SCRUM-29 → "SCRUM"). Payment stays the
# default so its deploys are byte-for-byte unchanged; PLRS (and any future project) gets its own block.
# Every field is overridable via env: HERMES_<PREFIX>_QA_PROJECT / _QA_URL / _QA_COMPOSE — so a new
# project needs no code change, just a docker-compose.qa.yml in its repo + (optionally) an env override.
_DEPLOY_TARGETS = {
    "SCRUM": {"project": "payment_qa", "url": "http://localhost:8001"},
    # mock_url = the stack's MockServer as seen from the HOST — the smoke arms a catch-all
    # expectation there so a happy path that calls the stub client (e.g. confirm → /charge)
    # gets a 200 instead of MockServer's 404 → app 500. Empty/absent → skipped.
    "PLRS":  {"project": "plrs_qa",    "url": "http://localhost:8003",
              "mock_url": "http://localhost:1083"},
}


def _deploy_config(issue_key: str, workspace: str = None) -> dict:
    """Resolve the QA deploy target (project name, base URL, compose file, health path).

    ลำดับความสำคัญ: **env override > .olympus/project.json ของรีโป > ตาราง _DEPLOY_TARGETS**

    ตารางที่ hardcode ไว้ข้างบนแปลว่าเพิ่มโปรเจกต์ใหม่ต้องมาแก้โค้ดของ Olympus ซึ่งผิดทิศ —
    รีโปเป็นฝ่ายรู้ว่าตัวเอง build ยังไง ฟัง port ไหน health check ที่ path อะไร (21 ต.ค. 2026)
    ตารางจึงเหลือไว้เป็นค่าสุดท้ายเท่านั้น เพื่อให้ payment/PLRS ที่ยังไม่มี manifest
    ได้ผลลัพธ์เหมือนเดิมทุกประการ · env ยังชนะทุกอย่าง เพราะคนคุมเครื่องต้องสั่งทับได้
    โดยไม่ต้องไปแก้รีโปของคนอื่น
    """
    from core.tools.project_manifest import deploy_overrides
    prefix = (issue_key or "").split("-")[0].upper()
    try:
        m = deploy_overrides(workspace or settings.AGENT_WORKSPACE)
    except ValueError as e:
        # manifest อ่านไม่ออก = ดังทันที ห้ามเงียบแล้วตกไปใช้ค่าเดิม เพราะคนเขียนไฟล์นั้น
        # ตั้งใจเปลี่ยนปลายทาง deploy — การ deploy ไปที่เดิมเงียบๆ คือสิ่งที่อันตรายกว่า error
        raise RuntimeError(f"Hermes: {e}") from e
    t = _DEPLOY_TARGETS.get(prefix)
    if t is None:
        # A project nobody registered gets NO target, never payment's: the old fallback would have
        # run `docker compose -p payment_qa` on ONODE's compose file and replaced payment's QA
        # stack (found 2 Nov 2026, before ONODE-2's deploy). Only a declaration makes a target.
        declared = {k: os.getenv(f"HERMES_{prefix}_QA_{k.upper()}") or m.get(k)
                    for k in ("project", "url")}
        if not (declared["project"] and declared["url"]):
            raise RuntimeError(
                f"Hermes: project '{prefix}' declares no QA deploy target — add \"deploy\": "
                f"{{\"project\", \"url\", \"compose\", \"health_path\"}} to its "
                f".olympus/project.json (or set HERMES_{prefix}_QA_PROJECT / _URL). "
                f"Refusing to guess one.")
        t = {"project": declared["project"], "url": declared["url"]}

    def pick(env_suffix, manifest_key, fallback):
        v = os.getenv(f"HERMES_{prefix}_QA_{env_suffix}")
        if v is not None:
            return v
        return m.get(manifest_key, fallback)

    return {
        "project": pick("PROJECT", "project", t["project"]),
        "url": pick("URL", "url", t["url"]).rstrip("/"),
        "compose": pick("COMPOSE", "compose", QA_COMPOSE_DEFAULT),
        "health_path": pick("HEALTH_PATH", "health_path", QA_HEALTH_PATH),
        "mock_url": (pick("MOCK_URL", "mock_url", t.get("mock_url", "")) or "").rstrip("/"),
    }


# The demo stack, keyed the same way as the QA target. Only PLRS has one today; a project without
# an entry simply skips this step.
_SANDBOX_TARGETS = {
    "PLRS": {"project": "plrs_sandbox", "compose": "docker-compose.sandbox.yml",
             "url": "http://localhost:8004", "db_port": "5439"},
}


def _deploy_sandbox(issue_key: str, workspace: str) -> str:
    """Rebuild the demo stack from the same main, apply the same migration, and prove it answers.

    Never fails the deploy: QA is what the pipeline gates on, and a broken demo box must not block
    a correct release. But it must SAY so — the sandbox drifting silently is exactly how it ended
    up serving 500s on signup for days with every QA check green.
    """
    prefix = (issue_key or "").split("-")[0].upper()
    t = _SANDBOX_TARGETS.get(prefix)
    if not t:
        return "ℹ️ sandbox: no demo stack configured for this project — skipped"

    lines = []
    try:
        rc = subprocess.run(
            f'docker compose -p {t["project"]} -f {t["compose"]} up -d --build',
            shell=True, cwd=workspace, capture_output=True, text=True, timeout=900)
        if rc.returncode != 0:
            return f"⚠️ sandbox: rebuild failed — {(rc.stderr or '')[-200:]}"
        lines.append("rebuilt")

        # the SAME schema_changes QA just got — the sandbox has its own database
        from core.tools.apollo_client import get_design_contract
        from core.schema_gate import validate_schema_changes
        contract = get_design_contract(issue_key) or {}
        stmts = [s for s in (contract.get("schema_changes") or []) if isinstance(s, str) and s.strip()]
        if stmts and not validate_schema_changes(stmts, contract.get("breaking_changes")):
            import re as _re
            import psycopg2
            from core.config import env_value
            uri = _re.sub(r":(\d+)/", f':{t["db_port"]}/', env_value(f"SCHEMA_DB_{prefix}") or "")
            conn = psycopg2.connect(uri, connect_timeout=5)
            conn.autocommit = True
            try:
                with conn.cursor() as cur:
                    for s in stmts:
                        cur.execute(s)
            finally:
                conn.close()
            lines.append(f"applied {len(stmts)} migration(s)")
        elif stmts:
            lines.append("migrations SKIPPED (failed validation — see the QA step)")

        # a smoke of its own: the sandbox has no automated coverage at all, so one honest check
        # that the app boots and answers beats none. /web/sandbox is the page the demo starts on.
        # `up -d` returns as soon as the container is STARTED, not once uvicorn is serving, so the
        # first fetch reliably lands on a closed socket — poll instead of crying wolf every deploy.
        last = ""
        for attempt in range(10):
            try:
                r = make_session().get(f'{t["url"]}/web/sandbox', timeout=10)
                if r.status_code == 200:
                    lines.append(f"/web/sandbox 200" + (f" (after {attempt + 1} tries)"
                                                        if attempt else ""))
                    break
                last = f"answered {r.status_code}"
            except Exception as pe:
                last = str(pe).splitlines()[0][:80]
            time.sleep(3)
        else:
            return f"⚠️ sandbox: {' · '.join(lines)} — /web/sandbox never came up ({last})"
    except Exception as e:
        return f"⚠️ sandbox: {' · '.join(lines) or 'rebuild'} — {str(e).splitlines()[0][:150]}"
    return f"🧪 sandbox: {' · '.join(lines)}"


def _sync_to_main(issue_key: str) -> tuple:
    """Clone/refresh Hermes's deploy workspace to merged origin/main.
    A deploy workspace is disposable (unlike a dev workspace) → hard reset is correct."""
    from core.tools.git_ops import git_setup_workspace, run_git_cmd
    ws = settings.AGENT_WORKSPACE  # payment_Hermes (Hermes is a dev-repo agent)
    # reuse robust clone + token auth; it may leave us on a feature branch — we force main next
    git_setup_workspace(issue_key, agent_name="Hermes")
    run_git_cmd("git fetch origin main", cwd=ws)
    run_git_cmd("git checkout -B main origin/main", cwd=ws)
    run_git_cmd("git reset --hard origin/main", cwd=ws)
    sha = run_git_cmd("git rev-parse --short HEAD", cwd=ws).strip()
    return ws, sha


def _deploy_qa(workspace: str, cfg: dict) -> tuple:
    """Bring up the isolated QA stack from the workspace. Returns (ok, log_tail)."""
    compose_path = os.path.join(workspace, cfg["compose"])
    if not os.path.exists(compose_path):
        return False, f"{cfg['compose']} not found in workspace (is it merged to main?)"
    cmd = ["docker", "compose", "-p", cfg["project"], "-f", cfg["compose"], "up", "-d", "--build"]
    logger.info(f"🚢 Deploying QA stack: {' '.join(cmd)} (cwd={workspace})")
    try:
        res = subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return False, "docker compose up timed out after 600s"
    out = (res.stdout or "") + (res.stderr or "")
    return res.returncode == 0, out[-800:]


def _healthcheck(cfg: dict, timeout_s: int = 150) -> bool:
    """Poll the QA API until it answers 200 (or timeout)."""
    session = make_session()  # plain — localhost, no spoofing
    deadline = time.time() + timeout_s
    url = cfg["url"] + cfg["health_path"]
    while time.time() < deadline:
        try:
            r = session.get(url, timeout=5)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def _run_qa_sql(cfg: dict, workspace: str, statements: list) -> list:
    """Run SQL against the QA `db` container — used for smoke-test setup (seed FK prerequisites) and
    teardown (remove them). Project-agnostic: execs psql inside the db service using ITS OWN
    $POSTGRES_USER/$POSTGRES_DB env (set in the compose), so no per-project creds live in Hermes.
    Returns a list of issue strings (empty = all ok)."""
    import shlex
    issues = []
    for k, sql in enumerate(statements or []):
        if not isinstance(sql, str) or not sql.strip():
            continue
        inner = 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c ' + shlex.quote(sql)
        cmd = ["docker", "compose", "-p", cfg["project"], "-f", cfg["compose"],
               "exec", "-T", "db", "sh", "-c", inner]
        try:
            res = subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, timeout=30)
            if res.returncode != 0:
                issues.append(f"  ⚠️ sql[{k}] rc={res.returncode}: {((res.stderr or res.stdout) or '')[-140:]}")
        except Exception as e:
            issues.append(f"  ⚠️ sql[{k}]: {e}")
    return issues


_TIME_FROM = ("from", "start", "since", "start_time", "from_time")
_TIME_TO = ("to", "end", "until", "end_time", "to_time")


def _query_params(declared: list, payload) -> tuple:
    """Build the query string for a report endpoint. Values come from the worked example when it
    happens to name them; time-window params get a RELATIVE window (now-60m .. now) because the
    example's timestamps (if any) would be historical and the smoke runs at an unknowable wall clock.
    Returns (params, unfilled) — `unfilled` names make the status check lenient."""
    if not declared:
        return {}, []
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).replace(microsecond=0)
    src = payload if isinstance(payload, dict) else {}
    params, unfilled = {}, []
    for name in declared:
        # time params are ALWAYS relative — an example's own timestamp is historical the moment it
        # is written, so trusting it would query an empty window
        if name.lower() in _TIME_FROM:
            params[name] = (now - timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        elif name.lower() in _TIME_TO:
            params[name] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif name in src and not isinstance(src[name], (dict, list)):
            params[name] = src[name]
        else:
            unfilled.append(name)
    return params, unfilled


_DATE_FIELDS = ("date", "day", "on_date", "report_date", "summary_date")


# An environment variable the QA stack is said to set: SCREAMING_SNAKE with at least one
# underscore. ONODE-35 (8 Nov 2026): the claim's prose said "the MAX=0 kill switch" and a bare
# `MAX` was read as a setting the compose lacked — a halted deploy on a word, while the two
# settings the claim really named ("…_GLOBAL_MAX … high enough") were never checked at all.
_ENV_NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
_ENV_CLAIM = re.compile(r"(?<![\w-])(" + _ENV_NAME + r")\s*=\s*([\w.\-]+)")
_ENV_MENTION = re.compile(r"(?<![\w-])(" + _ENV_NAME + r")(?![\w-])")


def _qa_isolation_gaps(contract: dict, compose_path: str) -> list:
    """deploy.qa_isolation (7 Nov 2026): a contract's `shared_state[].qa_isolation` that says the
    QA stack sets NAME=VALUE must be true of the compose Hermes deploys. ONODE-29's contract
    promised `PASSES_RATE_LIMIT_MAX=1000000`; nobody had added it (infra is a person's change),
    the functional suite — ONE client, fully parallel — tripped the real 30/min limiter, 146 tests
    went red across 9 cards and the chain revised a card for it. [] when there is no claim or no
    compose to judge."""
    claims, named = [], set()
    for s in (contract or {}).get("shared_state") or []:
        if isinstance(s, dict):
            text = str(s.get("qa_isolation") or "")
            what = str(s.get("what") or "")[:60]
            for m in _ENV_CLAIM.finditer(text):
                claims.append((m.group(1), m.group(2), what))
                named.add(m.group(1))
            # a variable the claim NAMES without a value ("sets X and Y high enough") is a claim
            # about the compose too: it must set it, whatever value it picks
            for m in _ENV_MENTION.finditer(text):
                if m.group(1) not in named:
                    claims.append((m.group(1), None, what))
                    named.add(m.group(1))
    # `qa_env` (ONODE-42, 9 Nov 2026): the configuration the card's endpoint needs to answer at
    # all — a token QA's tests send. The compose must set it TO THAT VALUE (a default is enough),
    # or every acceptance test meets 401/503; the value is never printed (it may be a credential).
    qa_env = (contract or {}).get("qa_env")
    qa_env = {k: v for k, v in qa_env.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(qa_env, dict) else {}
    if not claims and not qa_env:
        return []
    try:
        with open(compose_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    gaps = []
    for name, value in qa_env.items():
        lines = [ln for ln in text.splitlines() if re.search(r"\b" + re.escape(name) + r"\s*[:=]", ln)]
        if not lines:
            gaps.append(f"{name} (qa_env) — the contract says the QA stack runs with it; "
                        f"{os.path.basename(compose_path)} never sets it, so the endpoint answers "
                        f"not-configured to every test")
        elif not any(value in ln for ln in lines):
            gaps.append(f"{name} (qa_env) — {os.path.basename(compose_path)} sets it, but not to the "
                        f"value the contract declares, so QA's tests are refused")
    claims = [c for c in claims if c[0] not in qa_env]
    for name, value, what in claims:
        if not re.search(r"\b" + re.escape(name) + r"\s*[:=]", text):
            gaps.append(f"{name}{'=' + value if value else ''} ({what}) — the contract says the QA stack sets it; "
                        f"{os.path.basename(compose_path)} never does, so the functional suite meets the "
                        f"real behaviour")
    return gaps


def _smoke_body(request_shape, payload) -> tuple:
    """Build the smoke's request BODY from the contract's declared `request` shape.

    A worked_example's `input` is written for the rules_code ORACLE, which for a report card is the
    derivable aggregates ({bookings, fees, penalties, platform_fee_per_txn}) — not the HTTP body
    ({date}). POSTing the example verbatim then 400s a perfectly healthy deploy (PLRS-25). So:
    honour the example only when it actually covers the declared fields, otherwise synthesize —
    date-ish fields get TODAY (the day the smoke's seeded rows live on), anything else we cannot
    derive is left out and makes the status check lenient.
    Returns (body, unfilled)."""
    if not isinstance(request_shape, dict) or not request_shape:
        return (payload if isinstance(payload, (dict, list)) else None), []
    declared = list(request_shape.keys())
    src = payload if isinstance(payload, dict) else {}
    if all(k in src for k in declared):
        return payload, []                      # the example really is the body
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    body, unfilled = {}, []
    for name in declared:
        if name.lower() in _DATE_FIELDS:
            body[name] = today
        elif name in src:
            body[name] = src[name]
        else:
            unfilled.append(name)
    return body, unfilled


def _raw_request(request_shape, payload):
    """(body bytes, headers) when the worked example states the request ON THE WIRE — a `raw_body`
    text with its `content_type` — and the contract's `request` does not declare those as fields;
    else None.

    A card about how a body is PARSED cannot give its example as a JSON object: the content type
    and the exact text are the input (ONODE-46: `{"content_type": "application/json", "raw_body":
    "{bad"}`). ONODE-61 (16 Nov 2026) was the first such card with a HAPPY example —
    `{"content_type": "application/vnd.api+json", "raw_body": "{\"vehicle\": \"car\", …}"}` — and the
    smoke posted that dict itself as JSON. The healthy app answered 400 "vehicle is required", the
    deploy read as failed and the chain stopped with the fix live on QA."""
    if not isinstance(payload, dict) or not isinstance(payload.get("raw_body"), str):
        return None
    if isinstance(request_shape, dict) and ("raw_body" in request_shape or "content_type" in request_shape):
        return None                      # those are real body fields of this API, not a wire description
    ctype = payload.get("content_type")
    return payload["raw_body"].encode("utf-8"), {
        "Content-Type": ctype if isinstance(ctype, str) and ctype.strip() else "application/json"}


def _is_route_missing(response) -> bool:
    """Tell Starlette's "no such route" 404 from a handler's own 404.

    Both are 404, and a handler answering `{"detail": "Session not found"}` for row id 1 is a
    perfectly routed endpoint — the surface check flagged PLRS-48's session page as unimplemented
    on exactly that. Only the framework's default body means nothing is routed.
    """
    try:
        return response.json() == {"detail": "Not Found"}
    except Exception:
        return False        # an HTML 404 page came from a handler, so the route exists


HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


def _http_endpoints(contract: dict) -> list:
    """The contract's HTTP endpoints only. A card may deliver something that is not an HTTP route —
    ONODE-17's operator script (method "SCRIPT", path "api/scripts/quarantine_blank_txn_id.ts");
    smoking it as a URL built "http://localhost:8006api/scripts/…" and halted a correct deploy."""
    return [ep for ep in (contract.get("endpoints") or [])
            if isinstance(ep, dict) and str(ep.get("method", "")).upper() in HTTP_METHODS
            and str(ep.get("path", "")).startswith("/")]


def _surface_check(issue_key: str, cfg: dict) -> tuple:
    """Angle 1.5 — does the DEPLOYED app expose every endpoint the contract declares, by that METHOD?

    Every gate up to here reads the contract. None of them read the code, so an implementation that
    quietly picks a different shape sails through design review and only fails much later, wearing a
    disguise. PLRS-23's contract says `GET /web/staff/search?plate=`; the implementation shipped
    `POST /web/staff/search`. Eleven of Athena's cases and the deploy smoke would all have failed on
    a page that works fine — with nothing pointing at the mismatch.

    The probe is the method itself and the answer is unambiguous:
        404 → nothing is routed at that path
        405 → the path exists, but not by this method
        anything else (200, 400, 422 …) → the route is there and the handler ran
    Bodies are deliberately EMPTY: a handler validates before it writes, so an empty POST answers
    with its own "field is required" rather than creating anything. Returns (ok, report).
    """
    from core.tools.apollo_client import get_design_contract
    contract = get_design_contract(issue_key)
    if not contract:
        return True, "no design contract in Apollo — surface check skipped"

    session = make_session()
    problems, checked, declared_404 = [], 0, 0
    for ep in _http_endpoints(contract):
        method = str(ep["method"]).upper()
        path = re.sub(r"\{[^}]+\}", "1", str(ep["path"])).partition("?")[0]
        try:
            r = session.request(method, cfg["url"] + path, timeout=8)
        except Exception as e:                       # network trouble is not a contract verdict
            return True, f"surface check skipped — {type(e).__name__}: {str(e)[:60]}"
        checked += 1
        if r.status_code == 404 and _declares_not_found(contract, ep):
            # the card IS the not-found answer: its "endpoints" are requests that match no route,
            # and 404 is what the contract says they get. ONODE-66 (16 Nov 2026) shipped
            # {"detail": "Not Found"} for unknown routes, this check read its four example paths
            # as four unimplemented endpoints, and a correct deploy was recorded as failed.
            declared_404 += 1
            continue
        if r.status_code == 404 and _is_route_missing(r):
            problems.append(f"  ❌ {method} {ep['path']} — 404, nothing routed there")
        elif r.status_code == 405:
            allow = r.headers.get("allow", "?")
            problems.append(f"  ❌ {method} {ep['path']} — 405, the path exists but answers "
                            f"[{allow}]. The contract and the code disagree about the method.")

    if problems:
        return False, (f"contract declares {checked} endpoint(s); the deployed app disagrees:\n"
                       + "\n".join(problems))
    return True, (f"all {checked} declared endpoint(s) answer by the declared method"
                  + (f" ({declared_404} of them with the 404 the contract declares for them)" if declared_404 else ""))


def _declares_not_found(contract: dict, ep: dict) -> bool:
    """Does the CONTRACT say this endpoint's own answer is 404? (its `success`, on the endpoint or
    on the contract, carries status 404) — then a 404 from it is the deliverable, not a missing route."""
    for spec in (ep.get("success"), (contract or {}).get("success")):
        if isinstance(spec, dict) and spec.get("status") is not None:
            try:
                return int(spec["status"]) == 404
            except (TypeError, ValueError):
                return False
    return False


def _declared_success_names(contract: dict, method: str = "", path: str = ""):
    """The field names the contract's success body DECLARES (a dict spec), or None when the
    spec is prose. ONODE-29 (7 Nov 2026): the oracle's examples named `status_field` because
    `status` was taken by the HTTP code — an oracle convention, not a body field — and the smoke
    failed a correct deploy for a name no handler could return. When the spec is a dict, only
    names it declares are demanded; a prose spec keeps the example's names (the old behaviour)."""
    specs = []
    for ep in (contract or {}).get("endpoints") or []:
        if isinstance(ep, dict) and (not method or str(ep.get("method", "")).upper() == method.upper())                 and (not path or str(ep.get("path", "")) == path):
            specs.append(ep.get("success"))
    specs.append((contract or {}).get("success"))
    names = set()
    for spec in specs:
        body = spec.get("body") if isinstance(spec, dict) else None
        if isinstance(body, dict):
            names |= {str(k) for k in body}
    return names or None


def _missing_success_fields(happy: dict, expected_html, response, declared_spec=None) -> list:
    """Field NAMES the contract's success body declares that the response does not have.

    Names only, never values. A declared `session_id` comes back as whatever id the seed
    got and a `price` is Artemis's to verify, but a field that is simply ABSENT means the
    deployed handler is not returning the shape that was published — the same class of
    problem as a route answering the wrong method, which is why it belongs in the deploy
    gate and not in the functional suite.

    PLRS-50 is why this exists: the contract declared {session_id, endpoint, subscribed}
    and the handler returned everything except `subscribed`. A status-only smoke saw a
    201 and passed it, and the suite that should have caught it had dropped the assertion.
    """
    if expected_html:                       # a page card asserts markup, not fields
        return []
    expected = happy.get("expected")
    if not isinstance(expected, dict) or not expected:
        return []
    # An error-wrapper example nests the real body under "body"; unwrap before reading names.
    declared = expected.get("body") if isinstance(expected.get("body"), dict) else expected
    names = [k for k in declared if k not in ("status", "html_contains")]
    if declared_spec is not None:            # the contract's own shape decides what is demanded
        names = [k for k in names if k in declared_spec]
    if not names:
        return []
    try:
        body = response.json()
    except Exception:
        return []                           # not JSON — nothing this check can say
    if not isinstance(body, dict):
        return []
    return [k for k in names if k not in body]


def _is_happy_example(w) -> bool:
    """Is this worked example a success the smoke may send and expect a 2xx for?"""
    exp = w.get("expected") if isinstance(w, dict) else None
    if not isinstance(exp, dict) or not exp:
        return False  # expected: null / non-dict = an error/edge example, not a happy path
    # "status" may be an HTTP code (error-wrapper example: {"status": 409, "body": ...}) OR a
    # plain business field ({"status": "SOFT_LOCKED", ...} — PLRS-5). Only a numeric >= 400
    # marks an error example; a string/2xx business status is still a happy path.
    st = exp.get("status")
    if isinstance(st, int) and st >= 400:
        return False
    # An error written bare — {"detail": "vehicle must be car or motorcycle"} — is an error too.
    # ONODE-6 was a validation card whose every example was one: the smoke sent the first,
    # got the 400 the contract promised, and halted a correct deploy (3 Nov 2026).
    body = exp.get("body") if isinstance(exp.get("body"), dict) else exp
    if "detail" in body and set(body) <= {"detail", "status"}:
        return False
    return True


def _query_names_in_text(contract) -> list:
    """The query parameters a contract names only in its prose — `plate query parameter`,
    `?plate=` — in the order they first appear. ONODE-86 (20 Dec 2026): the endpoint's path was
    `/passes/{id}/cancellation` with no `?plate=`, every error and edge case said "the plate query
    parameter", and the smoke sent the GET without it: 400 'plate is required' on a correct deploy."""
    names = []

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            for m in re.finditer(r"\b([A-Za-z_]\w*)\s+query\s+param|[?&]([A-Za-z_]\w*)=", o):
                n = m.group(1) or m.group(2)
                if n.lower() not in ("the", "a", "an", "any", "each", "every", "this", "that") \
                        and n not in names:
                    names.append(n)
    walk(contract)
    return names


def _fill_path_params(path: str, example) -> str:
    """A templated path with each `{name}` filled from the example's input when it carries a plain
    value for that name (or its last word: `{pass_id}` ← `pass_id`, `id`), else 1 — the seed
    convention. Query strings are left to the caller."""
    inp = example.get("input") if isinstance(example, dict) else None
    inp = inp if isinstance(inp, dict) else {}

    def one(m):
        name = m.group(1).strip()
        for k in (name, name.split("_")[-1]):
            v = inp.get(k)
            if isinstance(v, (int, str)) and not isinstance(v, bool) and str(v).strip() \
                    and re.fullmatch(r"[\w.-]+", str(v).strip()):
                return str(v).strip()
        return "1"
    return re.sub(r"\{([^}]+)\}", one, str(path or "/"))


def _smoke_test(issue_key: str, cfg: dict, workspace: str) -> tuple:
    """Angle 2 — deploy SANITY smoke (NOT functional testing). SEED the contract's `setup` SQL (FK
    prerequisites), hit each HAPPY-path worked_example once and assert only a 2xx (deployed + routed +
    accepts valid input + no crash), then TEARDOWN the seed. Error/edge cases and exact-body
    correctness are left to Artemis (the functional suite). Returns (ok, report)."""
    from core.tools.apollo_client import get_design_contract
    contract = get_design_contract(issue_key)
    if not contract:
        return True, "no design contract in Apollo — smoke test skipped"
    endpoints = _http_endpoints(contract)
    examples = contract.get("worked_examples") or []
    if not endpoints or not examples:
        return True, ("contract has no HTTP endpoint/worked_examples — smoke test skipped"
                      if not (contract.get("endpoints") and not endpoints)
                      else "the card's surface is not HTTP (e.g. an operator SCRIPT) — smoke test skipped")
    # A measure-only card (core/perf_budget) names endpoints OTHER cards delivered, and its worked
    # examples are measurements ({"p95_ms": 210, …} → PASSED), not requests. ONODE-76 (20 Nov 2026):
    # the smoke POSTed that measurement to /passes/quote, got the 400 the endpoint rightly gives, and
    # failed a deploy that changed no code. The contract-surface check (each endpoint answers by its
    # method) and the regression cover what those endpoints do; k6 measures them.
    from core.perf_budget import is_measurement_card
    if is_measurement_card(contract):
        return True, ("measure-only card — its examples are measurements, not requests; the endpoints "
                      "are other cards' (contract surface + regression cover them), k6 measures them — "
                      "smoke test skipped")

    ep = endpoints[0]
    # A templated path ({id}, {booking_id}, …) resolves to 1 — the contract's setup convention
    # seeds exactly ONE row per entity on a fresh QA db, so the target's id is deterministic.
    # Without this the smoke POSTs the literal "{id}" → FastAPI 422 → a correct deploy fails.
    # …unless the happy example NAMES the value: ONODE-72's setup seeded pass 7 (the card's own example
    # says "pass id 7") and its example input carries `"id": "7"` — the smoke POSTed /passes/1/cancel,
    # got the 404 the contract promises for a missing pass, and failed a correct deploy (19 Nov 2026).
    path = _fill_path_params(ep.get("path", "/"),
                             next((w for w in examples if _is_happy_example(w)), None))
    # REPORT endpoints declare their query params in the path (`/lots/{id}/utilization?from=&to=`).
    # A worked_example's `input` for such a card describes DB STATE, not the query string, so sending
    # it as a body leaves from/to empty and the handler correctly 400s — a green deploy would fail the
    # gate (PLRS-24). Split the declared params off the path and fill what we can deterministically:
    # time-window names get a relative window (now-60m .. now); anything else must come from the
    # example input, and if it can't be filled the check falls back to "routed + handler ran".
    path, _, _qs = path.partition("?")
    declared = [p.split("=")[0] for p in _qs.split("&") if p.split("=")[0]] if _qs else []
    if not declared and str(ep.get("method") or "").upper() in ("GET", "HEAD", "DELETE"):
        # a read carries no body: a parameter the contract names only in prose is still a query
        # parameter, and the happy example's input holds its value (ONODE-86's `plate`)
        happy_in = (next((w for w in examples if _is_happy_example(w)), None) or {}).get("input")
        if isinstance(happy_in, dict):
            declared = [n for n in _query_names_in_text(contract)
                        if n in happy_in and not isinstance(happy_in[n], (dict, list))]
    url = cfg["url"] + path
    session = make_session()
    lines, passed = [], 0

    # SETUP — seed the parent rows the worked_examples depend on (POST /lots needs an owner via
    # lot.owner_id). SQL INSERT into the fresh QA db → deterministic ids (1,2,…) so owner_id:1 resolves.
    # SQL (not the API) so it works even before the parent's create-endpoint is deployed, and so the
    # matching teardown is possible (there is no DELETE endpoint).
    # CLEAN SLATE FIRST: the previous deploy's demo seed (and any leftovers) persists in the QA db,
    # and contract setups use explicit ids — seeding over old rows dup-key-fails. The contract's own
    # teardown (TRUNCATE … CASCADE) is exactly the reset it needs.
    _run_qa_sql(cfg, workspace, contract.get("teardown"))
    setup_issues = _run_qa_sql(cfg, workspace, contract.get("setup"))
    for s in setup_issues:
        print("🌱 setup" + s)
    lines += setup_issues

    # ARM THE STUB: a happy path that calls the integrations client (confirm → POST /charge) needs
    # MockServer to answer — without an expectation it 404s and the app 500s. Catch-all 200 with a
    # generic success body; best-effort (no mock_url / unreachable → skip, worst case is the old
    # behaviour). Reset in the teardown below so Athena/Artemis start from a clean MockServer.
    if cfg.get("mock_url"):
        # The stubbed charge's txn_id is UNIQUE per deploy. It was the constant "smoke_txn", so every
        # deploy left one more ACTIVE pass sharing it — and ONODE-23's `CREATE UNIQUE INDEX
        # passes_txn_id_unique` halted the deploy on four rows that were all Hermes's own (6 Nov 2026).
        # A smoke row is a deploy artefact; it must never look like a data defect.
        smoke_txn = f"smoke_txn_{int(time.time())}"
        try:
            session.put(f"{cfg['mock_url']}/mockserver/expectation", json={
                "httpRequest": {},
                "httpResponse": {"statusCode": 200,
                                 "body": '{"status": "SUCCESS", "txn_id": "%s"}' % smoke_txn},
            }, timeout=5)
        except Exception as e:
            lines.append(f"  ⚠️ could not arm MockServer catch-all: {e}")
    # SMOKE SCOPE = deploy sanity, NOT functional testing. Exercise only the HAPPY paths and assert
    # just the STATUS: a 2xx means the endpoint is deployed, routed, accepts a valid request, and
    # doesn't crash. Skip error-contract/edge examples and exact-body assertions — full correctness
    # (bodies, edges, errors) is Artemis's job (Athena test cases + per-test setup/teardown). This keeps
    # the deploy gate simple + robust instead of duplicating (and fighting) the functional suite.
    # ONE happy-path call is enough for a deploy sanity: take the first non-error example (the seeded
    # owner_id:1 case) and check a 2xx. Ignoring the other examples keeps the smoke robust even if the
    # contract's later examples reference ids `setup` didn't seed — those are Artemis's to cover.
    happy = next((w for w in examples if _is_happy_example(w)), None)
    checked = 0
    try:
        if happy is not None:
            checked = 1
            payload = happy.get("input")
            method = (ep.get("method") or "POST").upper()
            params, unfilled = _query_params(declared, payload)
            # GET/DELETE carry no body — an input dict on a read endpoint is state, not a payload
            kwargs = {"params": params} if params else {}
            if method not in ("GET", "HEAD", "DELETE"):
                request_shape = ep.get("request", contract.get("request"))
                wire = _raw_request(request_shape, payload)
                if wire:
                    kwargs["data"], kwargs["headers"] = wire
                    body = None
                else:
                    body, body_unfilled = _smoke_body(request_shape, payload)
                    unfilled += body_unfilled
                if body is not None:
                    # A [WEB] form POST is FORM-ENCODED, not JSON — the handler declares
                    # `field: str = Form(...)`, so a JSON body leaves every field unset and the
                    # page renders "<field> is required". PLRS-48's deploy failed twice that way
                    # while the endpoint was perfectly correct: sending the same values as a form
                    # returned the success fragment. The contract says which it is — its request
                    # shape spells out "(form-encoded)" — and /web/ paths are forms by definition.
                    is_form = str(ep.get("path", "")).startswith("/web/") or any(
                        "form-encoded" in str(v).lower()
                        for v in (request_shape or {}).values())
                    kwargs["data" if is_form else "json"] = body
            try:
                # allow_redirects=False or a declared 3xx can never be observed: requests would
                # follow the Location and hand back the LANDING page's 200, which is how
                # PLRS-85's signup (303 + Set-Cookie, by contract) read as "got 200, a full HTML
                # page". A redirect IS the answer for form posts that log a user in.
                r = session.request(method, url, timeout=8, allow_redirects=False, **kwargs)

                # ...but 307/308 are a different animal from 301/302/303. They preserve the
                # METHOD and mean "same resource, canonical URL" — FastAPI answers POST /lots
                # with 307 → /lots/ because the route is declared with a trailing slash, and
                # that is the framework being tidy, not the app answering. Following ONLY those
                # keeps the meaningful redirects (303 to a login page IS the answer for a gated
                # card) unfollowed. PLRS-98's deploy failed on a correct app for this reason.
                if r.status_code in (307, 308) and r.headers.get("Location"):
                    r = session.request(method, urljoin(url, r.headers["Location"]),
                                        timeout=8, allow_redirects=False, **kwargs)

                # A contract may declare that on THIS (deploy-gate) stack the correct
                # answer is not the happy path at all. PLRS-75's /sandbox/reset deletes
                # the whole database behind an env gate that QA deliberately leaves
                # closed — there, 403 with the declared detail is the answer that PROVES
                # the deploy is safe, and a 2xx would itself be the defect. The override
                # is explicit, per-contract, and carries its reason; it is never implied.
                smoke_exp = contract.get("smoke_expectation")
                if isinstance(smoke_exp, dict) and smoke_exp.get("status"):
                    want_status = int(smoke_exp["status"])
                    want_detail = smoke_exp.get("detail")
                    # For a redirect the body is empty by design — the evidence is the Location
                    # header, so `detail` (when given) is matched against it instead of r.text.
                    haystack = (r.headers.get("Location", "") if 300 <= r.status_code < 400
                                else r.text)
                    if r.status_code == want_status and (not want_detail or want_detail in haystack):
                        passed = 1
                        lines.append(f"  ℹ️ smoke_expectation met: {want_status} — "
                                     f"{smoke_exp.get('reason', 'declared by the contract')[:110]}")
                    else:
                        lines.append(f"  BAD: contract's smoke_expectation wants "
                                     f"{want_status} ({want_detail!r}), got {r.status_code}: "
                                     f"{r.text[:120]}")
                else:
                    expected_html = (happy.get("expected") or {}).get("html_contains") \
                        if isinstance(happy.get("expected"), dict) else None
                    # html_contains is normally a LIST of anchors ("name", "฿40/ชม.", "3/10") — the
                    # natural form when a page asserts several strings. `list in str` raises
                    # TypeError, and because this sits inside the request's try/except the crash was
                    # reported as "request error", pointing the diagnosis at the app instead of here
                    # (PLRS-46's deploy). A single string still works.
                    if isinstance(expected_html, str):
                        expected_html = [expected_html]
                    if 200 <= r.status_code < 300:
                        # a web/page card asserts the rendered markers, not a JSON body
                        missing = [a for a in (expected_html or [])
                                   if isinstance(a, str) and a not in r.text]
                        missing_fields = _missing_success_fields(
                            happy, expected_html, r, _declared_success_names(contract, method, str(ep.get("path", ""))))
                        if missing:
                            lines.append(f"  BAD happy-path: 2xx but HTML lacks {missing!r}")
                        elif missing_fields:
                            lines.append(
                                f"  BAD happy-path: 2xx but the success body is missing "
                                f"{missing_fields!r} — the contract declares them")
                        else:
                            passed = 1
                    elif unfilled and 400 <= r.status_code < 500:
                        # we could not build a valid request (params the contract never valued) — the
                        # 4xx still proves deployed + routed + handler ran, which is the smoke's scope
                        passed = 1
                        lines.append(f"  ⚠️ query params {unfilled} not derivable from the worked example"
                                     f" — accepted {r.status_code} as routed-and-running")
                    else:
                        lines.append(f"  BAD happy-path {payload!r}: got {r.status_code} (expected 2xx)")
            except Exception as e:
                lines.append(f"  BAD happy-path {payload!r}: request error {e}")
    finally:
        # TEARDOWN — always remove the seeded rows so re-runs and Artemis start from a clean DB.
        _run_qa_sql(cfg, workspace, contract.get("teardown"))
        if cfg.get("mock_url"):
            try:
                session.put(f"{cfg['mock_url']}/mockserver/reset", timeout=5)
            except Exception:
                pass

    report = (f"smoke {passed}/{checked} happy-path returned 2xx against {cfg['url']} "
              f"(full functional correctness is Artemis's job)")
    if lines:
        report += "\n" + "\n".join(lines)
    return passed == checked, report


def _seed_demo_data(cfg: dict, workspace: str) -> str:
    """Idempotent DEMO seed for MANUAL testing/demos — runs the deployed repo's scripts/seed_qa.sql
    (if present) AFTER the smoke test, whose teardown TRUNCATEs the tables. Project-agnostic: any repo
    that ships scripts/seed_qa.sql gets its demo data (re)populated each deploy; no file → skip.
    The automated tests self-seed and do NOT rely on this."""
    seed_path = os.path.join(workspace, "scripts", "seed_qa.sql")
    if not os.path.exists(seed_path):
        return "no scripts/seed_qa.sql — demo seed skipped"
    try:
        sql = open(seed_path, encoding="utf-8").read()
    except OSError as e:
        return f"demo seed skipped (read error: {e})"
    issues = _run_qa_sql(cfg, workspace, [sql])
    return "demo seed applied (scripts/seed_qa.sql)" if not issues else "demo seed issues:" + " ".join(issues)


def _diagnose_failure(stage: str, error_text: str, workspace: str, cfg: dict) -> dict:
    """Angle 1 — LLM failure diagnosis (brain-on-demand). Gather container logs + the
    compose file and ask the model for a structured root-cause + fix + whether a retry
    might help. Returns {root_cause, category, fix, retry_recommended}."""
    logs = ""
    try:
        res = subprocess.run(["docker", "compose", "-p", cfg["project"], "-f", cfg["compose"],
                              "logs", "--tail", "40", "api"],
                             cwd=workspace, capture_output=True, text=True, timeout=30)
        logs = ((res.stdout or "") + (res.stderr or ""))[-1500:]
    except Exception:
        pass
    compose_txt = ""
    try:
        with open(os.path.join(workspace, cfg["compose"]), encoding="utf-8") as f:
            compose_txt = f.read()[:1500]
    except Exception:
        pass

    from core.llm_client import query_qwen
    prompt = [
        {"role": "system", "content":
            "You are a DevOps engineer diagnosing a failed container deploy. Reply with ONE "
            "JSON object only: {\"root_cause\": str, \"category\": one of "
            "[transient, config, code, unknown], \"fix\": str, \"retry_recommended\": bool}. "
            "category=transient means a plain retry will likely succeed (e.g. a dependency "
            "was not ready yet). No prose outside the JSON."},
        {"role": "user", "content":
            f"Deploy failed at stage: {stage}\nError: {error_text}\n\n"
            f"--- container logs (tail) ---\n{logs}\n\n--- {cfg['compose']} ---\n{compose_txt}"},
    ]
    default = {"root_cause": "undiagnosed", "category": "unknown",
               "fix": "inspect logs manually", "retry_recommended": False}
    try:
        resp = query_qwen(prompt, agent="Hermes", temperature=0.0, think=False, timeout=90)
        if resp.startswith("Error:"):
            default["fix"] = f"LLM unavailable ({resp[:60]})"
            return default
        m = re.search(r"\{.*\}", resp, re.DOTALL)
        if m:
            d = json.loads(m.group(0))
            return {**default, **{k: d.get(k, default[k]) for k in default}}
    except Exception as e:
        default["fix"] = f"diagnosis parse failed: {e}"
    return default


def _fmt_diag(d: dict) -> str:
    return (f"   🧠 Diagnosis: {d.get('root_cause')} [{d.get('category')}]\n"
            f"   🔧 Fix: {d.get('fix')}")


def _go_no_go(issue_key: str, workspace: str) -> tuple:
    """Angle 3 — pre-deploy go/no-go gate. The DECISION is deterministic (blocks only on
    hard facts); the LLM is an ADVISOR that flags regression risk but never hard-blocks,
    so deploys stay predictable. Returns (proceed, report)."""
    from core.tools.git_ops import run_git_cmd

    # deterministic block: is the ticket's change actually merged onto main?
    try:
        log = run_git_cmd("git log -30 --oneline", cwd=workspace)
    except Exception as e:
        return True, f"GO (could not read git log: {e})"  # don't block on infra hiccup
    if issue_key.upper() not in log.upper():
        return False, (f"HOLD — no merged commit mentioning {issue_key} on main. Nothing to "
                       f"deploy for this ticket (is the PR merged?).")

    # LLM advisory (never blocks): does the change touch anything the contract marks out-of-scope?
    advisory = ""
    try:
        from core.tools.apollo_client import get_design_contract
        contract = get_design_contract(issue_key) or {}
        oos = contract.get("out_of_scope") or []
        commit = run_git_cmd(f'git log -1 --format=%H -i --grep={issue_key}', cwd=workspace).strip()
        changed = run_git_cmd(f"git show --stat --format= {commit}", cwd=workspace) if commit else ""
        if oos and changed:
            from core.llm_client import query_qwen
            prompt = [
                {"role": "system", "content":
                    "You are a release reviewer. Given files a change touched and a list of things "
                    "that must NOT change (out-of-scope), reply with ONE JSON: "
                    "{\"risk\": one of [none, low, high], \"note\": short reason}. Advisory only."},
                {"role": "user", "content": f"Out-of-scope (must not change):\n{oos}\n\n"
                                            f"Files changed by {issue_key}:\n{changed[:1200]}"},
            ]
            resp = query_qwen(prompt, agent="Hermes", temperature=0.0, think=False, timeout=60)
            if not resp.startswith("Error:"):
                mm = re.search(r"\{.*\}", resp, re.DOTALL)
                if mm:
                    d = json.loads(mm.group(0))
                    if d.get("risk") in ("low", "high"):
                        advisory = f"⚠️ {d.get('risk')} regression risk — {d.get('note')}"
    except Exception:
        pass  # advisory is best-effort; never blocks

    return True, "GO" + (f"  ({advisory})" if advisory else "")


def run_hermes_deploy(issue_key: str, job_id: str = None) -> str:
    """Deploy merged main to the QA env, smoke-test it against the design contract, and
    signal Artemis. Deterministic pipeline + LLM brain-on-demand (self-heal + advisory gate)."""
    log_filename = agent_log_path("hermes", issue_key=issue_key, job_id=job_id)
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger
    try:
        print("=" * 50)
        print("🪽 Launching Hermes (Deploy)...")
        print(f"📅 Time: {datetime.now()} | Ticket: {issue_key}")
        print("=" * 50)
        cfg = None

        max_attempts = 2
        for attempt in range(max_attempts):
            last = attempt == max_attempts - 1

            # 1. sync
            try:
                ws, sha = _sync_to_main(issue_key)
                print(f"✅ Synced workspace to origin/main @ {sha}")
            except Exception as e:
                logger.exception("sync failed")
                return f"❌ Deploy FAILED at sync: {e}"

            # the target is read from the repo AFTER the sync: on a project's first deploy there
            # is no clone before it, and a manifest read from nothing is "not declared"
            try:
                cfg = _deploy_config(issue_key, ws)
            except RuntimeError as e:
                return f"⛔ Deploy refused: {e}"
            print(f"🎯 QA target: project={cfg['project']} url={cfg['url']} compose={cfg['compose']}")

            # 1.5 go/no-go gate — deterministic block + LLM advisory (once, first attempt only)
            if attempt == 0 and os.getenv("HERMES_SKIP_GATE", "false").lower() != "true":
                proceed, gate_report = _go_no_go(issue_key, ws)
                print(f"🚦 Go/No-Go: {gate_report}")
                if not proceed:
                    return f"⛔ {gate_report}"

            # 2. bring up QA stack
            ok, log_tail = _deploy_qa(ws, cfg)
            if not ok:
                diag = _diagnose_failure("stack-up", log_tail, ws, cfg)
                if diag.get("retry_recommended") and not last:
                    print(f"⚠️ Stack-up failed (transient). {_fmt_diag(diag)}\n🔁 Retrying...")
                    time.sleep(5)
                    continue
                return f"❌ Deploy FAILED bringing up QA stack:\n{log_tail}\n{_fmt_diag(diag)}"
            print(f"✅ QA stack up ({cfg['project']})")

            # 3. health-check
            if not _healthcheck(cfg):
                diag = _diagnose_failure("health-check", f"{cfg['url']}{cfg['health_path']} never returned 200", ws, cfg)
                if diag.get("retry_recommended") and not last:
                    print(f"⚠️ Health-check failed (transient). {_fmt_diag(diag)}\n🔁 Retrying...")
                    time.sleep(5)
                    continue
                return f"❌ Deploy up but health-check FAILED.\n{_fmt_diag(diag)}"
            print(f"✅ Health-check OK: {cfg['url']}")

            # 3.5 migration ritual: apply the contract's ADDITIVE schema_changes to the live QA DB
            #     BEFORE the smoke — create_all never ALTERs an existing table, so a card that adds
            #     a column (PLRS-26 subscription_fee) would otherwise boot green and crash on first
            #     query. Statements are gate-checked idempotent (IF NOT EXISTS): re-deploys no-op.
            from core.tools.apollo_client import get_design_contract
            from core.schema_gate import apply_schema_changes
            _contract = get_design_contract(issue_key) or {}
            # A project that VERSIONS its database (.olympus/project.json "migrations", 16 Nov 2026)
            # is brought up to the changelog its own repo carries, by its own tool — the database
            # then says which card it is at, and can be taken back (core/migrations). The card's
            # file must say what the contract says, or nothing runs.
            from core import migrations as _mg
            try:
                _mcfg = _mg.declared(issue_key)
            except ValueError as _e:
                return f"❌ Deploy halted — {_e}"
            if _mcfg:
                _gaps = _mg.file_problems(ws, issue_key, _contract, _mcfg)
                if _gaps:
                    return ("❌ Deploy halted — the database changelog does not say what the contract says:\n"
                            + "\n".join(f"  - {g}" for g in _gaps))
                mig_ok, mig_report = _mg.update(issue_key, ws, cfg=_mcfg)
                print(f"{'✅' if mig_ok else '❌'} Schema version: {mig_report}")
                if not mig_ok:
                    return f"❌ Deploy halted — the database could not be brought up to the changelog:\n{mig_report}"
            else:
                mig_ok, mig_report = apply_schema_changes(issue_key,
                                                          _contract.get("schema_changes"),
                                                          _contract.get("breaking_changes"))
                print(f"{'✅' if mig_ok else '❌'} Schema ritual: {mig_report}")
                if not mig_ok:
                    return f"❌ Deploy halted — schema_changes failed to apply:\n{mig_report}"

            # 3.6 ritual's reverse direction: every column the merged ORM expects must now EXIST
            #     in the live QA DB. A column added in models.py that the contract never declared
            #     gets no ALTER (create_all skips existing tables) → boots green, dies on first
            #     query. Post-ritual is the only honest moment to check this.
            from core.schema_gate import verify_orm_columns
            orm_ok, orm_report = verify_orm_columns(issue_key, ws)
            print(f"{'✅' if orm_ok else '❌'} ORM↔DB: {orm_report.splitlines()[0]}")
            if not orm_ok:
                return (f"❌ Deploy halted — merged code expects schema the live QA DB will not "
                        f"have:\n{orm_report}\n"
                        f"   Fix: declare the listed statement(s) in the design contract's "
                        f"schema_changes (Prometheus owns the contract) and redeploy — do NOT "
                        f"ALTER the DB by hand, the sandbox and every future rebuild would fall "
                        f"behind again.")

            # 3.7 the same direction for code that has no ORM: the SQL the merged source will SEND
            #     (ONODE's TypeScript repositories). Until 16 Nov 2026 a repo without models.py got
            #     "ORM check skipped" and nothing looked at what its queries name.
            from core.schema_gate import verify_code_sql
            sql_ok, sql_report = verify_code_sql(issue_key, ws)
            print(f"{'✅' if sql_ok else '❌'} Code SQL↔DB: {sql_report.splitlines()[0]}")
            if not sql_ok:
                return (f"❌ Deploy halted — the merged code's SQL names schema the live QA DB does not "
                        f"have:\n{sql_report}\n"
                        f"   Fix: declare the missing table/column in the design contract's schema_changes "
                        f"(Prometheus owns the contract) and redeploy — do NOT ALTER the DB by hand.")

            # 3.8 does the deployed surface match the contract's? Before the smoke, because a
            #     method mismatch makes the smoke fail for a reason that reads like broken code.
            surface_ok, surface_report = _surface_check(issue_key, cfg)
            print(f"{'✅' if surface_ok else '❌'} Contract surface: {surface_report}")
            if not surface_ok:
                return (f"❌ Deploy halted — the code does not expose what the contract "
                        f"declares:\n{surface_report}\n"
                        f"   Fix whichever is wrong. Every downstream artifact (Athena's cases, "
                        f"the robot suite) is written from the contract, so shipping the other "
                        f"shape fails all of them at once, far from here.")

            # 3.9 the contract's QA-isolation claims are true of this compose (deploy.qa_isolation)
            iso_gaps = _qa_isolation_gaps(_contract, os.path.join(ws, str(cfg.get("compose") or "")))
            print(f"{'✅' if not iso_gaps else '❌'} QA isolation: "
                  + ("every variable the contract claims is set" if not iso_gaps else "; ".join(iso_gaps)))
            if iso_gaps:
                return ("❌ Deploy halted — the contract's shared_state promises QA isolation the compose "
                        "does not provide:\n" + "\n".join(f"  - {g}" for g in iso_gaps)
                        + "\n   Fix: a person adds the variable to the compose (infra, not the card's code) — "
                        "the functional stack lifts the limit, the security stack keeps the real one — then "
                        "redeploy (python run_fullchain.py <KEY> code.merged).")

            # 4. contract-driven smoke test (angle 2)
            smoke_ok, smoke_report = _smoke_test(issue_key, cfg, ws)
            print(f"{'✅' if smoke_ok else '❌'} {smoke_report}")

            # 4a. RUN IT AGAIN. The smoke seeds, calls, and tears down — so if the teardown really
            # undoes the happy path, a second identical run must also pass. When it does not, the
            # teardown is missing a table the REQUEST wrote to, and the card is now armed to fail
            # on its next deploy for a reason that has nothing to do with that deploy. PLRS-106
            # found this: signup writes users AND drivers, the teardown cleared only drivers, and
            # the second run got "This email is already registered" instead of the 303.
            if smoke_ok:
                again_ok, again_report = _smoke_test(issue_key, cfg, ws)
                if not again_ok:
                    print("❌ smoke is not repeatable")
                    return (f"❌ Deployed, but the smoke only passes ONCE. The first run was green "
                            f"and an identical second run failed:\n{again_report}\n\n"
                            f"The contract's `teardown` does not undo what the happy path WRITES — "
                            f"it is missing a table the request itself creates rows in (a signup "
                            f"writes users as well as drivers; a booking writes reservations as "
                            f"well as its seed). Every later deploy of this card would fail here "
                            f"for a reason that has nothing to do with that deploy. Add the missing "
                            f"table(s) to `teardown` and deploy again.")
                print("✅ smoke is repeatable — the teardown undoes the happy path")

            if not smoke_ok:
                # a smoke failure = the deployed code disagrees with the design contract → NOT transient
                diag = _diagnose_failure("smoke-test", smoke_report, ws, cfg)
                return (f"❌ Deployed but SMOKE TEST FAILED — the running API disagrees with the "
                        f"design contract:\n{smoke_report}\n{_fmt_diag(diag)}")

            # 4b. (re)populate demo data for MANUAL testing/demos — the smoke teardown TRUNCATEs the
            #     tables, so this idempotent seed runs AFTER the smoke to leave the QA env with sample
            #     owners/lots/spots a person can poke. Automated tests self-seed and ignore this.
            print(f"🌱 {_seed_demo_data(cfg, ws)}")

            # 4c. THE DEMO STACK GETS THE SAME DEPLOY. The sandbox was brought up by hand with
            #     `docker compose up`, so it never received a migration — its schema silently fell
            #     behind every card that added a column. On 2026-08-04 it turned out to be missing
            #     users.driver_id from PLRS-97, which meant member signup had been answering 500
            #     there for days: the demo's whole member persona was dead and no test noticed,
            #     because nothing automated ever points at the sandbox.
            print(_deploy_sandbox(issue_key, ws))

            # 4d. A MOBILE APP CARD: the API above is what the app talks to; now build the app
            #     against it and install it on the emulator Maestro drives (core/mobile_deploy).
            #     Only an app that declares deploy.android — every other card skips this.
            try:
                from core import mobile_deploy
                from core.tools.project_manifest import load_manifest
                mcfg = mobile_deploy.config(load_manifest(ws, issue_key))
            except ValueError as e:
                return f"⛔ Deploy refused: {e}"
            if mcfg:
                m_ok, m_report = mobile_deploy.build_and_install(ws, mcfg)
                print(f"{'✅' if m_ok else '❌'} {m_report}")
                if not m_ok:
                    return (f"❌ Deployed the API, but the mobile app did not reach the emulator "
                            f"— QA has nothing to drive:\n{m_report}")

            # 4e. ONE DEPLOYMENT PER KIND OF TEST (core/environments): the same merged code goes to
            #     the declared security / perf stacks so the red team and load tests never touch
            #     the stack the functional suite runs on. Reported, never blocking — the functional
            #     deploy above already passed.
            try:
                from core import environments as _envs
                for line in _envs.deploy_all(issue_key, ws, cfg["compose"], cfg["health_path"],
                                             _contract.get("schema_changes"),
                                             _contract.get("breaking_changes")):
                    print(f"🧪 environment {line}")
            except ValueError as e:
                print(f"❌ environments: {e}")

            # 5. signal Artemis (via Apollo KB)
            from core.tools.apollo_client import record_deploy_signal
            sig = record_deploy_signal(issue_key, cfg["url"], status="deployed")
            print(f"📡 {sig}")

            return (f"✅ DEPLOYED {issue_key} to QA env @ {cfg['url']} (main @ {sha}).\n"
                    f"   {smoke_report.splitlines()[0]}\n   {sig}\n"
                    f"   Artemis can now run against {cfg['url']} (gate: deploy signal + test CSV).")

        return "❌ Deploy FAILED after retries."
    finally:
        if 'dual_logger' in locals():
            dual_logger.close()


def run_hermes_task(task: str, job_id: str = None) -> str:
    """Entry point matching the agent runner/MCP pattern. Extracts the ticket key."""
    m = re.search(TICKET_KEY, task or "")
    if not m:
        return "❌ No Jira ticket key found in the task (e.g. 'Deploy SCRUM-29 to QA')."
    return run_hermes_deploy(m.group(0), job_id=job_id)
