"""A2A gateway — the HTTP face of the agent mesh (Mode 3).

Serves each agent's card at /agents/{name}/.well-known/agent.json (A2A standard), accepts
events at POST /events, and turns a GitHub PR-merge webhook into a 'code.merged' event —
that webhook is the auto-trigger that starts the self-driving chain with no orchestrator.
Dead-lettered events are inspectable at /events/deadletter.

Run: python run_a2a.py   (uvicorn on :8100)
"""
import os
import logging
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, HTMLResponse

from a2a.bus import BUS, make_event
from a2a.choreography import register_all, CHOREOGRAPHY

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
logger = logging.getLogger("A2A.gateway")

GATEWAY_BASE = "http://localhost:8100"

# A2A agent cards — capabilities + the events each consumes/emits
AGENT_CARDS = {
    "prometheus": {"name": "Prometheus", "role": "Solution Architect",
                   "capabilities": ["design_contract"],
                   "consumes": ["design.requested"], "emits": ["design.ready"]},
    "themis": {"name": "Themis", "role": "Reviewer (tier-2 quality gate)",
               "capabilities": ["review_design", "review_tests", "review_code"],
               "consumes": ["design.ready", "testcsv.ready", "code.ready"],
               "emits": ["design.approved", "design.rejected",
                         "testcsv.approved", "testcsv.rejected",
                         "code.reviewed", "code.approved", "code.rejected", "code.merged"]},
    "athena": {"name": "Athena", "role": "Test Designer",
               "capabilities": ["test_design"],
               "consumes": ["design.approved"], "emits": ["testcsv.ready"]},
    "hephaestus": {"name": "Hephaestus", "role": "Developer",
                   "capabilities": ["implement_code", "open_pr"],
                   "consumes": ["testcsv.approved"],
                   "emits": ["code.ready"]},
    "hermes": {"name": "Hermes", "role": "Deploy",
               "capabilities": ["deploy_qa", "smoke_test"],
               "consumes": ["code.merged"], "emits": ["deploy.done"]},
    "artemis": {"name": "Artemis", "role": "Test Automation",
                "capabilities": ["robot_tests"],
                "consumes": ["deploy.done"], "emits": ["tests.passed", "tests.failed"]},
    "apollo": {"name": "Apollo", "role": "Knowledge + Reporting",
               "capabilities": ["ask", "publish_contract", "deploy_signal", "dashboard"],
               "consumes": ["code.merged"], "emits": []},
}
for _n, _c in AGENT_CARDS.items():
    _c["endpoint"] = f"{GATEWAY_BASE}/agents/{_n}/tasks"

app = FastAPI(title="Olympus A2A Gateway")
# who may look and who may change anything (OLY-71): GitHub sign-in, operator / viewer, audit log
from a2a.auth import install as _install_auth  # noqa: E402
_install_auth(app)

# Choreography = the handlers that auto-drive real agents (Ollama/git/docker). ON by
# default (bare `python run_a2a.py` on the host). In the slim Docker image it's turned
# OFF (A2A_CHOREOGRAPHY=off) so the container is a durable event hub + monitor + cards,
# while the heavy agents keep running on the host where their toolchain lives.
CHOREOGRAPHY_ON = os.getenv("A2A_CHOREOGRAPHY", "on").lower() not in ("off", "0", "false", "no")
if CHOREOGRAPHY_ON:
    register_all(BUS)
    logger.info("choreography ON — events auto-drive agents")
else:
    logger.info("choreography OFF — gateway is a durable event hub + monitor only")


@app.get("/")
def index(request: Request):
    """A person's browser goes to the home page (OLY-65 sent it to the monitor; OLY-66 gave every
    role a home that answers what waits for a person); a program asking for JSON still gets the
    service card."""
    if "text/html" in (request.headers.get("accept") or ""):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/home", status_code=307)
    return {"service": "Olympus A2A Gateway", "agents": list(AGENT_CARDS),
            "event_types": list(CHOREOGRAPHY),
            "store": BUS.store.name, "choreography": "on" if CHOREOGRAPHY_ON else "off",
            "endpoints": ["/home", "/home/data", "/ask.js", "/monitor", "/cards", "/dashboards", "/trace/{key}", "/health", "/agents",
                          "/agents/{name}/.well-known/agent.json",
                          "POST /events", "/events", "/events/deadletter",
                          "POST /webhooks/github"]}


@app.get("/health")
def health():
    """Liveness + which durable backend is active (used by the Docker healthcheck)."""
    return {"ok": True, "store": BUS.store.name,
            "choreography": "on" if CHOREOGRAPHY_ON else "off",
            "events": len(BUS.log), "dead_letter": len(BUS.dead_letter)}


@app.get("/kb/stats")
def kb_stats():
    """Live knowledge-base counts — Apollo's substrate (Neo4j). Apollo isn't an event
    stage, so the monitor shows it as the always-on foundation and tracks what the system
    *remembers*: tickets, code, test cases, RF keywords. Best-effort — returns
    available=false if Neo4j is unreachable so the monitor degrades gracefully."""
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    pwd = os.getenv("NEO4J_PASSWORD", "password")
    q = """
    MATCH (t:Ticket)       RETURN 'tickets'    AS k, count(t)  AS c
    UNION ALL MATCH (c:CodeNode)    RETURN 'code'       AS k, count(c)  AS c
    UNION ALL MATCH (tc:TestCase)   RETURN 'test_cases' AS k, count(tc) AS c
    UNION ALL MATCH (r:TestRun)     RETURN 'test_runs'  AS k, count(r)  AS c
    UNION ALL MATCH (rk:RobotKeyword) RETURN 'keywords' AS k, count(rk) AS c
    """
    # most-recent Jenkins/Robot run — the QA line's latest verdict
    q_run = """
    MATCH (run:TestRun)
    OPTIONAL MATCH (run)-[e:EXECUTED]->(:TestCase)
    WITH run, count(e) AS total, sum(CASE WHEN e.status='PASS' THEN 1 ELSE 0 END) AS passed
    RETURN run.run_id AS run_id, run.source AS source, run.build_number AS build,
           toString(run.started_at) AS started, total, passed
    ORDER BY run.started_at DESC LIMIT 1
    """
    try:
        from neo4j import GraphDatabase
        counts = {}
        latest_run = None
        with GraphDatabase.driver(uri, auth=(user, pwd)) as driver:
            with driver.session() as session:
                for rec in session.run(q):
                    counts[rec["k"]] = rec["c"]
                r = session.run(q_run).single()
                if r:
                    latest_run = {"run_id": r["run_id"], "source": r["source"],
                                  "build": r["build"], "started": r["started"],
                                  "total": r["total"], "passed": r["passed"]}
        return {"available": True, "store": "neo4j", "counts": counts, "latest_run": latest_run}
    except Exception as e:
        return {"available": False, "error": str(e)[:200]}


@app.get("/agents")
def list_agents():
    return {"agents": list(AGENT_CARDS.values())}


@app.get("/agents/{name}/.well-known/agent.json")
def agent_card(name: str):
    card = AGENT_CARDS.get(name.lower())
    if not card:
        return JSONResponse({"error": f"no agent '{name}'"}, status_code=404)
    return card


@app.post("/events")
async def post_event(request: Request):
    body = await request.json()
    etype = body.get("type")
    if not etype:
        return JSONResponse({"error": "missing 'type'"}, status_code=400)
    payload = body.get("payload") or {}
    # Normalize the classic mistake: issue_key at the TOP level instead of inside payload —
    # 2026-07-30 a code.merged emitted that way sailed through as an unusable event and the
    # chain silently did nothing. Fold it in instead of punishing the caller.
    if "issue_key" in body and "issue_key" not in payload:
        payload["issue_key"] = body["issue_key"]
    if etype in CHOREOGRAPHY and not payload.get("issue_key"):
        return JSONResponse(
            {"error": f"'{etype}' is a chain event and requires payload.issue_key",
             "expected": {"type": etype, "payload": {"issue_key": "PLRS-XX"}}},
            status_code=422)
    evt = BUS.emit(make_event(etype, payload))
    resp = {"accepted": True, "event": {"id": evt["id"], "type": evt["type"]}}
    # A chain event with nobody listening is the silent-failure mode this endpoint used to allow:
    # this hub process runs with choreography OFF, so handlers only exist inside a live
    # run_fullchain. Say so out loud instead of letting the caller believe the chain will move.
    if not BUS._handlers.get(etype):
        if etype in CHOREOGRAPHY:
            resp["warning"] = (f"NO HANDLER ran for '{etype}' — this process is an event hub "
                               f"(choreography off) and no chain run is attached. To actually "
                               f"drive the chain: POST http://localhost:8090/run "
                               f"{{\"issue_key\": \"{payload.get('issue_key', 'PLRS-XX')}\", "
                               f"\"entry\": \"{etype}\"}}")
        else:
            resp["warning"] = (f"'{etype}' is not a known chain event "
                               f"(known: {sorted(CHOREOGRAPHY)}) — recorded for the monitor only.")
    return resp


@app.get("/events")
def events(limit: int = 50):
    return {"count": len(BUS.log), "events": BUS.log[-limit:]}


@app.get("/events/deadletter")
def deadletter():
    return {"count": len(BUS.dead_letter), "dead_letter": BUS.dead_letter}


@app.post("/events/clear")
def clear_events():
    """Reset the monitor: wipe the event stream (+ dead-letter). The agent 'working/idle' badges
    are derived client-side from the event stream, so a killed run can leave an agent stuck
    'working' (its completion event never fired) — this clears that stale state."""
    BUS.clear()
    return {"cleared": True}


_LOG_AGENTS = {"prometheus", "themis", "athena", "hephaestus", "hermes", "artemis", "apollo"}

@app.get("/logs/{agent}")
def agent_log(agent: str, lines: int = 40):
    """Tail the newest job log for one agent so the monitor can show what it's doing live.
    The container has the repo bind-mounted (.:/app), so it reads the same files the
    host agents write. Whitelisted agent names only (no path traversal)."""
    import os, glob
    agent = (agent or "").lower()
    if agent not in _LOG_AGENTS:
        return {"agent": agent, "error": "unknown agent", "lines": []}
    root = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")
    base = os.path.join(root, agent)
    # + the MCP job's process output (logs/mcp_jobs/<agent>_<job>.out, since 2 Nov 2026): every MCP
    # job runs in its own process, and a job that dies before the agent opens its log (an import
    # error, a bad .env) leaves its traceback ONLY there — without it this panel would keep
    # showing the previous round's log as if it were the current one
    files = (glob.glob(os.path.join(base, "*.log"))
             + glob.glob(os.path.join(root, "mcp_jobs", f"{agent}_*.out")))
    if not files:
        return {"agent": agent, "file": None, "lines": [], "running": False}
    newest = max(files, key=os.path.getmtime)
    try:
        with open(newest, encoding="utf-8", errors="replace") as f:
            tail = [ln.rstrip("\n") for ln in f.readlines()[-max(1, min(lines, 300)):]]
    except OSError as e:
        return {"agent": agent, "file": os.path.basename(newest), "error": str(e)[:120], "lines": []}
    import time as _t
    age = _t.time() - os.path.getmtime(newest)
    return {"agent": agent, "file": os.path.basename(newest), "lines": tail,
            "age_s": round(age, 1), "running": age < 30}  # written to in last 30s ~ active


@app.get("/monitor", response_class=HTMLResponse)
def monitor():
    """Live operational view — polls /events + /events/deadletter and shows the pipeline
    flow, where the work is, and what's dead-lettered."""
    import os
    path = os.path.join(os.path.dirname(__file__), "monitor.html")
    with open(path, encoding="utf-8") as f:
        return f.read()


def _page(name: str) -> str:
    with open(os.path.join(os.path.dirname(__file__), name), encoding="utf-8") as f:
        return f.read()


@app.get("/theme.css")
def theme_css():
    """OLY-66: one stylesheet for every page (warm grey + sage, Anuphan) — four pages each with
    their own :root had drifted into four looks."""
    from fastapi.responses import Response
    return Response(_page("theme.css"), media_type="text/css")


ASK_TAG = '<script src="/ask.js" defer></script>'


@app.get("/ask.js")
def ask_js():
    """OLY-68: the "ask Apollo" box every page carries. It calls the ask service on the person's own
    machine (127.0.0.1:8091, a2a/ask.py) — the gateway holds no LLM key and forwards nothing."""
    from fastapi.responses import Response
    return Response(_page("ask.js"), media_type="application/javascript")


@app.get("/home", response_class=HTMLResponse)
def home_page():
    """OLY-66: what waits for a person, what is in flight, the headline numbers — per role."""
    return _page("home.html")


@app.get("/cards", response_class=HTMLResponse)
def cards_page():
    """OLY-65: every card the chain worked on, one row each, with a link to its trace page."""
    return _page("cards.html")


@app.get("/dashboards", response_class=HTMLResponse)
def dashboards_page():
    """OLY-65: the Grafana dashboards and Jenkins jobs, named and grouped, one click each."""
    return _page("dashboards.html")


def _rates() -> dict:
    import json as _json
    try:
        return _json.loads(os.getenv("MODEL_RATES_JSON", "{}")) or {}
    except Exception:
        return {}


def _retired() -> list:
    return [p.strip().upper() for p in _env_value("KB_RETIRED_PROJECTS", "").split(",") if p.strip()]


def _pg():
    import psycopg2
    return psycopg2.connect(host=os.getenv("TOKEN_DB_HOST", "host.docker.internal"),
                            port=int(os.getenv("TOKEN_DB_PORT", "5432")),
                            dbname=os.getenv("TOKEN_DB_NAME", "olympus"),
                            user=os.getenv("TOKEN_DB_USER", "postgres"),
                            password=os.getenv("TOKEN_DB_PASSWORD", "secretpassword"), connect_timeout=4)


@app.get("/cards/data")
def cards_data():
    """The card list (a2a.cards — the one definition), plus whether each has a trace page yet."""
    rows, errors = _load_cards()
    return {"cards": rows, "errors": errors, "unpriced_note": "a model with no MODEL_RATES_JSON rate is left out of USD"}


def _kb_projects():
    """Projects the KB holds cards of → count (a2a.cards.kb_projects). Best-effort: {} and the reason."""
    from a2a import cards as _cards
    try:
        from neo4j import GraphDatabase
        with GraphDatabase.driver(os.getenv("NEO4J_URI", "bolt://localhost:7687"),
                                  auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "password"))) as drv:
            with drv.session() as session:
                return _cards.kb_projects((r["key"] for r in session.run(_cards.PROJECTS_CYPHER)), _retired()), None
    except Exception as e:  # noqa: BLE001
        return {}, f"neo4j projects: {str(e)[:120]}"


def _load_cards():
    from a2a import cards as _cards
    rates, retired = _rates(), _retired()
    errors, pg, rows = [], None, []
    try:
        pg = _pg()
    except Exception as e:
        errors.append(f"postgres: {str(e)[:120]}")
    try:
        from neo4j import GraphDatabase
        with GraphDatabase.driver(os.getenv("NEO4J_URI", "bolt://localhost:7687"),
                                  auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "password"))) as drv:
            with drv.session() as session:
                rows = _cards.load(pg, session, rates, retired)
    except Exception as e:
        errors.append(f"neo4j: {str(e)[:120]}")
        if pg is not None:
            try:
                rows = _cards.load(pg, None, rates, retired)
            except Exception as e2:
                errors.append(f"postgres: {str(e2)[:120]}")
    finally:
        if pg is not None:
            pg.close()
    for r in rows:
        r["trace"] = _trace_file(r["key"]) is not None
    return rows, errors


@app.get("/home/data")
def home_data(project: str = ""):
    """OLY-66: the home page in one answer. Every part is best-effort: a store that does not answer
    leaves its part empty and is named in `errors`, never a 500."""
    import datetime as _dt
    from a2a import hub, cards as _cards
    retired = _retired()
    root = next((b for b in _state_roots() if os.path.isdir(os.path.join(b, "logs"))), _state_roots()[-1])
    rows, errors = _load_cards()
    kb, kb_err = _kb_projects()
    if kb_err:
        errors.append(kb_err)
    projects = sorted({r["project"] for r in rows} | set(kb))
    project = (project or "").upper() or ("ONODE" if "ONODE" in projects else (projects[0] if projects else ""))
    snap = hub.github_snapshot(root)
    items = hub.local_items(root, retired) + hub.github_items(snap, retired)
    try:
        ops = ops_status()
    except Exception as e:  # noqa: BLE001
        ops = {}
        errors.append(f"ops: {str(e)[:120]}")
    statuses = {r["key"]: r.get("status") or "" for r in rows}
    flight = hub.in_flight(list(BUS.log), statuses, items, _dt.datetime.now(_tz()).replace(tzinfo=None),
                           gate3=ops.get("gate3_projects") or {})
    exec_ = {"cost_by_agent": [], "weeks": []}
    try:
        pg = _pg()
        try:
            with pg, pg.cursor() as cur:
                cur.execute("SET TIME ZONE %s", (os.getenv("DASHBOARD_TZ", "Asia/Bangkok"),))
                cur.execute(hub.COST_BY_AGENT_SQL, (project + "-%",))
                exec_["cost_by_agent"] = hub.cost_by_agent(cur.fetchall(), _rates(), _cards.price)
                cur.execute(hub.WEEKS_SQL, (project + "-%",))
                exec_["weeks"] = [{"week": w, "cards": int(n)} for w, n in cur.fetchall()]
                cur.execute(hub.PROJECT_RUN_SQL, (project, project))
                ops = dict(ops, tests=hub.project_run(cur.fetchone()))
        finally:
            pg.close()
    except Exception as e:  # noqa: BLE001
        errors.append(f"postgres: {str(e)[:120]}")
    done = sorted((r for r in rows if r["project"] == project and (r.get("status") or "").lower() == "done"),
                  key=lambda r: r.get("last") or "", reverse=True)[:6]
    mine = [i for i in items if not i["project"] or i["project"] == project]
    summary = {r["key"]: r.get("summary") or "" for r in rows}
    for f in flight:
        f["summary"] = summary.get(f["key"], "")
    failing = [{"key": r["key"], "summary": r.get("summary") or "", "fail": r.get("fail") or 0, "cases": r.get("cases") or 0}
               for r in rows if r["project"] == project and (r.get("fail") or 0) > 0]
    return {"project": project, "projects": projects, "kb_cards": kb.get(project, 0),
            "headline": hub.headline(rows, project), "waiting": mine,
            "in_flight": [f for f in flight if f["project"] == project],
            "delivered": done, "failing": failing, "exec": exec_, "ops": ops,
            "rejects": hub.recent_rejects(root, project), "security": security_stats(),
            "github_at": (snap or {}).get("at"), "stages": hub.STAGES, "roles": hub.ROLE_NAMES,
            "errors": errors}


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.getenv("DASHBOARD_TZ", "Asia/Bangkok"))
    except Exception:  # noqa: BLE001
        import datetime as _dt
        return _dt.timezone(_dt.timedelta(hours=7))


def _trace_file(key: str):
    import re as _re
    if not _re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", key or ""):
        return None
    for base in _state_roots():
        p = os.path.join(base, "logs", "trace", f"{key}.html")
        if os.path.isfile(p):
            return p
    return None


@app.get("/trace/{key}", response_class=HTMLResponse)
def trace_page(key: str):
    """A card's trace page (tools.trace_card writes logs/trace/<KEY>.html on the host; the KB sync
    round keeps them fresh). The page is self-contained and escapes everything outsiders wrote."""
    import html as _html
    key = (key or "").strip().upper()
    p = _trace_file(key)
    if p:
        with open(p, encoding="utf-8") as f:
            page = f.read()
        # the trace page is a file the KB sync round writes; the ask box is added as it is served, so
        # every page — old ones too — can be asked about (OLY-68)
        return page.replace("</body>", ASK_TAG + "</body>", 1) if "</body>" in page else page + ASK_TAG
    k = _html.escape(key)
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>{k}</title><body style='font:15px system-ui;padding:40px'>"
        f"<p>ยังไม่มีหน้า trace ของ <b>{k}</b></p><p>สร้างบนเครื่อง:</p>"
        f"<pre>python -m tools.trace_card {k}</pre><p>(ใส่ <code>--evidence</code> เพื่อรันเทสสดแล้วเก็บ request/response)</p>"
        f"<p><a href='/cards'>← กลับไปหน้า Cards</a></p>", status_code=404)


@app.get("/dashboards/data")
def dashboards_data():
    """Grafana dashboards from the repo's provisioning folder (title, uid, description) and the host
    Jenkins jobs, read from the files that define them — never a list kept here by hand."""
    import glob as _glob
    import json as _json
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dash = []
    for f in sorted(_glob.glob(os.path.join(root, "grafana", "dashboards", "*.json"))):
        try:
            with open(f, encoding="utf-8") as fh:
                d = _json.load(fh)
            dash.append({"title": d.get("title") or os.path.basename(f), "uid": d.get("uid"),
                         "description": d.get("description") or "", "panels": len(d.get("panels") or []),
                         "tags": d.get("tags") or []})
        except Exception:
            continue
    jobs, jobs_from = [], "jenkins"
    try:   # Jenkins's own list (its jobs come from two repos); the host job files are the fallback
        import urllib.request as _u
        base = os.getenv("JENKINS_INTERNAL_URL", "http://host.docker.internal:8080").rstrip("/")
        url = base + "/api/json?tree=jobs%5Bname,color,lastBuild%5Bnumber,timestamp,result%5D%5D"
        with _u.urlopen(url, timeout=4) as r:
            for j in _json.loads(r.read().decode("utf-8")).get("jobs") or []:
                lb = j.get("lastBuild") or {}
                jobs.append({"name": j.get("name"), "color": j.get("color") or "",
                             "result": lb.get("result"), "number": lb.get("number"), "ts": lb.get("timestamp")})
    except Exception:
        jobs_from = "files"
        jobs = [{"name": os.path.splitext(os.path.basename(f))[0]}
                for f in sorted(_glob.glob(os.path.join(root, "jenkins", "host", "jobs", "*.xml")))]
    return {"grafana": os.getenv("GRAFANA_URL", "http://localhost:3000"), "dashboards": dash,
            "jenkins": os.getenv("JENKINS_URL", "http://localhost:8080"), "jobs": jobs, "jobs_from": jobs_from}


@app.get("/security/stats")
def security_stats():
    """The red/blue team box on /monitor: findings by status and severity (security_findings, the
    table Ares writes and Aegis updates) and today's Ares/Aegis token spend. Best-effort."""
    try:
        import psycopg2
        conn = psycopg2.connect(host=os.getenv("TOKEN_DB_HOST", "host.docker.internal"),
                                port=int(os.getenv("TOKEN_DB_PORT", "5432")),
                                dbname=os.getenv("TOKEN_DB_NAME", "olympus"),
                                user=os.getenv("TOKEN_DB_USER", "postgres"),
                                password=os.getenv("TOKEN_DB_PASSWORD", "secretpassword"),
                                connect_timeout=4)
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SET TIME ZONE %s", (os.getenv("DASHBOARD_TZ", "Asia/Bangkok"),))
                cur.execute("SELECT to_regclass('security_findings')")
                findings, latest = [], []
                if cur.fetchone()[0]:
                    cur.execute("SELECT status, severity, COUNT(*) FROM security_findings GROUP BY 1, 2")
                    findings = [{"status": s, "severity": v, "n": n} for s, v, n in cur.fetchall()]
                    cur.execute("SELECT id, severity, status, title, fix_card FROM security_findings "
                                "WHERE status NOT IN ('closed', 'false_positive') ORDER BY array_position(ARRAY['critical','high',"
                                "'medium','low','info'], severity), found_at DESC LIMIT 5")
                    latest = [dict(zip(("id", "severity", "status", "title", "fix_card"), r))
                              for r in cur.fetchall()]
                cur.execute("SELECT agent, COALESCE(SUM(input_tokens+output_tokens),0) FROM agent_token_usage "
                            "WHERE agent IN ('Ares','Aegis') AND ts >= date_trunc('day', now()) GROUP BY agent")
                spend = {a: int(t) for a, t in cur.fetchall()}
            return {"available": True, "findings": findings, "open": latest, "today": spend}
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        return {"available": False, "error": str(e)[:200]}


@app.get("/token/stats")
def token_stats():
    """Live LLM token throughput from agent_token_usage (Postgres). Best-effort — the
    monitor shows tokens/sec and total spend, filling as agents run."""
    host = os.getenv("TOKEN_DB_HOST", "host.docker.internal")
    port = int(os.getenv("TOKEN_DB_PORT", "5432"))
    name = os.getenv("TOKEN_DB_NAME", "olympus")
    user = os.getenv("TOKEN_DB_USER", "postgres")
    pwd = os.getenv("TOKEN_DB_PASSWORD", "secretpassword")
    try:
        import psycopg2
        conn = psycopg2.connect(host=host, port=port, dbname=name, user=user,
                                password=pwd, connect_timeout=4)
        try:
            with conn, conn.cursor() as cur:
                # day/month boundaries follow the viewer's wall clock, not UTC — otherwise
                # "today" flips at 07:00 local for a UTC+7 user. Override via DASHBOARD_TZ.
                cur.execute("SET TIME ZONE %s", (os.getenv("DASHBOARD_TZ", "Asia/Bangkok"),))
                # "this run" used to mean ONE run_id — the most recent row's — and every agent
                # outside it showed a blank box. That breaks the pipeline's normal shape: Athena
                # and Hephaestus run as SEPARATE processes in parallel, so they get DIFFERENT
                # run_ids, and whichever wrote last hid the other completely (PLRS-46: Hephaestus
                # showed 600k while Athena, mid-run with 90 calls recorded, showed nothing).
                #
                # Each agent box now reports that AGENT's own most recent run — which is what the
                # box was always meant to answer, "what is this agent burning right now". The
                # headline totals sum those per-agent runs.
                cur.execute("""
                    SELECT u.agent, COUNT(*), COALESCE(SUM(u.input_tokens+u.output_tokens),0),
                           ROUND((SUM(u.output_tokens)/NULLIF(SUM(u.eval_duration_s),0))::numeric,1),
                           MAX(u.ts)
                    FROM agent_token_usage u
                    JOIN (
                        SELECT DISTINCT ON (agent) agent, run_id
                        FROM agent_token_usage
                        WHERE run_id IS NOT NULL
                        ORDER BY agent, ts DESC
                    ) latest ON latest.agent = u.agent AND latest.run_id = u.run_id
                    GROUP BY u.agent
                """)
                per_agent = {r[0]: {"calls": int(r[1]), "tokens": int(r[2]),
                                    "tok_s": float(r[3] or 0), "last_ts": r[4]}
                             for r in cur.fetchall()}
                run = {
                    "calls": sum(a["calls"] for a in per_agent.values()),
                    "total_tokens": sum(a["tokens"] for a in per_agent.values()),
                    "avg_tokens_per_s": round(
                        sum(a["tok_s"] for a in per_agent.values()), 1),
                    "by_agent": {k: {kk: vv for kk, vv in v.items() if kk != "last_ts"}
                                 for k, v in per_agent.items()},
                }

                # rolling calendar-day / calendar-month totals (server tz) for the header
                cur.execute(
                    "SELECT "
                    "COALESCE(SUM(input_tokens+output_tokens) FILTER (WHERE ts >= date_trunc('day', now())),0), "
                    "COALESCE(SUM(input_tokens+output_tokens) FILTER (WHERE ts >= date_trunc('month', now())),0) "
                    "FROM agent_token_usage")
                day_tok, month_tok = cur.fetchone()

                # per-agent totals for TODAY — so always-on agents (Apollo, whose KB syncs run
                # outside any chain run_id) can show usage even when they're not in "this run".
                cur.execute(
                    "SELECT agent, COALESCE(SUM(input_tokens+output_tokens),0), "
                    "ROUND((SUM(output_tokens)/NULLIF(SUM(eval_duration_s),0))::numeric,1) "
                    "FROM agent_token_usage WHERE ts >= date_trunc('day', now()) GROUP BY agent")
                day_by_agent = {r[0]: {"tokens": int(r[1]), "tok_s": float(r[2] or 0)}
                                for r in cur.fetchall()}

                # LIVE ACTIVITY — the ground truth for the monitor's "working" light. An agent
                # emitting tokens IS working, however it was launched (chain / direct runner /
                # MCP). The event-derived state cannot see this: a direct `run_athena.py` emits
                # no chain events at all, and a STOPPED chain leaves its last event unsettled
                # forever — which pinned the light on the wrong agent card indefinitely.
                # The window ADAPTS to how long this agent's calls actually take: a row is only
                # written when a call COMPLETES, and a 72b generation runs 180s+, so a fixed
                # short window would blink off mid-generation. Clamped so a finished agent
                # still clears within a few minutes.
                cur.execute(
                    "SELECT DISTINCT ON (agent) agent, "
                    "EXTRACT(EPOCH FROM (now() - ts)), eval_duration_s, issue_key "
                    "FROM agent_token_usage ORDER BY agent, ts DESC")
                active = {}
                for agent, ago, dur, key in cur.fetchall():
                    ago = float(ago or 0)
                    window = min(max(float(dur or 0) * 2.0, 90.0), 420.0)
                    if ago <= window:
                        active[agent] = {"seconds_ago": round(ago, 1),
                                         "window_s": round(window),
                                         "issue_key": key}
        finally:
            conn.close()
        return {"available": True, "run": run, "active": active,
                "day": {"total_tokens": int(day_tok), "by_agent": day_by_agent},
                "month": {"total_tokens": int(month_tok)}}
    except Exception as e:
        return {"available": False, "error": str(e)[:200]}


@app.get("/token/breakdown")
def token_breakdown(days: int = 7):
    """Token spend sliced by MODEL, by PROJECT, and by day — the baseline a provider switch is
    judged against. Everything here already exists per row (model, issue_key, ts); it was simply
    never surfaced, so 'is DeepSeek cheaper than the pod?' had no before-picture to compare to.

    Cost is reported ONLY for models with a configured rate (MODEL_RATES_JSON, $/1M tokens:
    {"deepseek-chat": {"in": 0.27, "cached_in": 0.07, "out": 1.10}}). Rates are never guessed —
    a model without one reports tokens and GPU-hours only, which is the honest unit for a
    self-hosted model you rent by the hour rather than by the token.
    """
    import json as _json
    days = max(1, min(int(days or 7), 90))
    rates = {}
    try:
        rates = _json.loads(os.getenv("MODEL_RATES_JSON", "{}")) or {}
    except Exception:
        rates = {}

    def _cost(model, inp, cached, out):
        from a2a.cards import price           # the one price formula (trace pages, /cards)
        v = price(model, inp, cached, out, rates)
        return None if v is None else round(v, 4)

    host = os.getenv("TOKEN_DB_HOST", "host.docker.internal")
    port = int(os.getenv("TOKEN_DB_PORT", "5432"))
    name = os.getenv("TOKEN_DB_NAME", "olympus")
    user = os.getenv("TOKEN_DB_USER", "postgres")
    pwd = os.getenv("TOKEN_DB_PASSWORD", "secretpassword")
    # rows written before the provider column existed are Ollama by definition
    PROV = "COALESCE(provider,'ollama')"
    WIN = "ts >= now() - (%s || ' days')::interval"
    try:
        import psycopg2
        conn = psycopg2.connect(host=host, port=port, dbname=name, user=user,
                                password=pwd, connect_timeout=4)
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SET TIME ZONE %s", (os.getenv("DASHBOARD_TZ", "Asia/Bangkok"),))

                cur.execute(
                    f"SELECT model, {PROV}, COUNT(*), COALESCE(SUM(input_tokens),0), "
                    f"COALESCE(SUM(cached_input_tokens),0), COALESCE(SUM(output_tokens),0), "
                    f"ROUND((COALESCE(SUM(eval_duration_s),0)/3600)::numeric,2) "
                    f"FROM agent_token_usage WHERE {WIN} GROUP BY model, {PROV} "
                    f"ORDER BY SUM(input_tokens+output_tokens) DESC", (days,))
                by_model = [{"model": m, "provider": p, "calls": int(c), "input": int(i),
                             "cached_input": int(ci), "output": int(o), "gpu_hours": float(g or 0),
                             "cost_usd": _cost(m, i, ci, o)}
                            for m, p, c, i, ci, o, g in cur.fetchall()]

                # project = the ticket-key prefix (PLRS-26 -> PLRS); un-keyed rows (KB syncs,
                # warmups) group under '—' rather than vanishing from the totals.
                cur.execute(
                    f"SELECT COALESCE(NULLIF(split_part(issue_key,'-',1),''),'—'), model, "
                    f"COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cached_input_tokens),0), "
                    f"COALESCE(SUM(output_tokens),0) "
                    f"FROM agent_token_usage WHERE {WIN} GROUP BY 1, 2 "
                    f"ORDER BY SUM(input_tokens+output_tokens) DESC", (days,))
                by_project_model = [{"project": pr, "model": m, "calls": int(c), "input": int(i),
                                     "cached_input": int(ci), "output": int(o),
                                     "cost_usd": _cost(m, i, ci, o)}
                                    for pr, m, c, i, ci, o in cur.fetchall()]

                # per-day per-model: the switch day shows up as a step change in this series
                cur.execute(
                    f"SELECT date_trunc('day', ts)::date, model, COALESCE(SUM(input_tokens),0), "
                    f"COALESCE(SUM(cached_input_tokens),0), COALESCE(SUM(output_tokens),0), COUNT(*) "
                    f"FROM agent_token_usage WHERE {WIN} GROUP BY 1, 2 ORDER BY 1, 2", (days,))
                daily = [{"day": str(d), "model": m, "input": int(i), "cached_input": int(ci),
                          "output": int(o), "calls": int(c), "cost_usd": _cost(m, i, ci, o)}
                         for d, m, i, ci, o, c in cur.fetchall()]
        finally:
            conn.close()

        totals = {
            "calls": sum(r["calls"] for r in by_model),
            "input": sum(r["input"] for r in by_model),
            "cached_input": sum(r["cached_input"] for r in by_model),
            "output": sum(r["output"] for r in by_model),
            "gpu_hours": round(sum(r["gpu_hours"] for r in by_model), 2),
        }
        priced = [r["cost_usd"] for r in by_model if r["cost_usd"] is not None]
        totals["cost_usd"] = round(sum(priced), 4) if priced else None
        totals["unpriced_models"] = [r["model"] for r in by_model if r["cost_usd"] is None]
        return {"available": True, "days": days, "totals": totals, "by_model": by_model,
                "by_project_model": by_project_model, "daily": daily}
    except Exception as e:
        return {"available": False, "error": str(e)[:200]}


def _env_value(name: str, default: str = "") -> str:
    """อ่านค่าจาก .env ของ repo (bind-mounted ที่ /app) — container นี้ไม่ได้รับ env พวกนี้
    ตอน start และตัว gateway ก็จงใจไม่ import core.config (slim image). best-effort."""
    val = os.getenv(name)
    if val:
        return val
    try:   # ใน slim image ไม่มี core/ — import พลาดแล้วถอยไปใช้ของเดิม ไม่ก๊อปตรรกะมาไว้ที่นี่
        from core.config import ENV_FILE as _shared
        candidates = (_shared,)
    except Exception:
        candidates = ("/app/.env",
                      os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   ".env"))
    for env_path in candidates:
        try:
            with open(env_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith(f"{name}="):
                        return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return default


def _env_matching(prefix: str, suffix: str) -> dict:
    """Every `<prefix><X><suffix>=value` in the process env and the repo's .env, keyed by X
    (the process env wins). Gate 3's mode is set per project as THEMIS_<P>_GATE3_MODE; the
    monitor chip showed only the global THEMIS_GATE3_MODE, so ONODE (auto) read "advisory"."""
    import re as _re
    pat = _re.compile(r"^" + _re.escape(prefix) + r"([A-Z0-9]+)" + _re.escape(suffix) + r"=(.*)$")
    found = {}
    try:
        from core.config import ENV_FILE as _shared
        candidates = (_shared,)
    except Exception:
        candidates = ("/app/.env",
                      os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   ".env"))
    for env_path in candidates:
        try:
            with open(env_path, encoding="utf-8") as f:
                for line in f:
                    m = pat.match(line.strip())
                    if m and m.group(2).strip():
                        found[m.group(1)] = m.group(2).split("#", 1)[0].strip()
            break
        except OSError:
            continue
    for k, v in os.environ.items():
        m = pat.match(f"{k}={v}")
        if m and v.strip():
            found[m.group(1)] = v.strip()
    return found


def _state_roots():
    """Where logs/ lives: /app in the container (the checkout is mounted there), else the
    checkout this file is in. c88a047 rewrote these loops as .env finders and left `base`
    undefined, so /ops/status answered 500 from 29 Oct to 31 Dec 2026 and every ops chip on
    /monitor read "gateway ไม่ตอบ"."""
    return ("/app", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@app.get("/ops/status")
def ops_status():
    """SCRUM-61: สถานะปฏิบัติการที่หน้า monitor ไม่เคยมีท่อให้เห็น —
    gate-3 mode (ระบบ merge เองอยู่หรือเปล่า), merge watcher (ยังเฝ้าอยู่ไหม),
    latest regression verdict (กรอง infra-fail ตาม SCRUM-57), และ token cap ที่ตั้งไว้."""
    out = {"gate3_mode": _env_value("THEMIS_GATE3_MODE", "off"),
           "run_token_cap": int(_env_value("RUN_TOKEN_CAP", "4000000") or 0)}
    retired = {p.strip().upper() for p in _env_value("KB_RETIRED_PROJECTS", "").split(",") if p.strip()}
    out["gate3_projects"] = {p: m for p, m in sorted(_env_matching("THEMIS_", "_GATE3_MODE").items())
                             if p not in retired}

    # merge watcher — state file ถูกเขียนทุกรอบ poll ⇒ mtime = last poll
    interval = int(_env_value("MERGE_WATCH_INTERVAL_S", "120") or 120)
    watcher = {"alive": False}
    for base in _state_roots():
        path = os.path.join(base, "logs", "merge_watcher_state.json")
        if os.path.exists(path):
            try:
                import json as _json
                import time as _time
                with open(path, encoding="utf-8") as f:
                    st = _json.load(f)
                age = int(_time.time() - os.path.getmtime(path))
                watcher = {"alive": age < 3 * interval, "last_poll_age_s": age,
                           "seen_prs": len(st.get("seen", {})),
                           "watermark": st.get("watermark", "")[:19]}
            except Exception as e:
                watcher = {"alive": False, "error": str(e)[:120]}
            break
    out["watcher"] = watcher

    # KB sync daemon (SCRUM-62) — state file ต่อรอบ; mtime = last round
    kb_interval = int(_env_value("KB_SYNC_INTERVAL_S", "1800") or 1800)
    kb = {"alive": False}
    for base in _state_roots():
        path = os.path.join(base, "logs", "kb_sync_state.json")
        if os.path.exists(path):
            try:
                import json as _json
                import time as _time
                with open(path, encoding="utf-8") as f:
                    st = _json.load(f)
                age = int(_time.time() - os.path.getmtime(path))
                kb = {"alive": age < 3 * kb_interval, "last_round_age_s": age,
                      "ok": bool(st.get("ok")), "drift_clean": bool(st.get("drift_clean"))}
                # SCRUM-65: "sync สำเร็จ" กับ "ถามแล้วเจอ" เป็นคนละสัญญาณ — chip แยกกัน
                pr = st.get("probe")
                if pr:
                    kb["probe"] = {k: pr.get(k) for k in
                                   ("clean", "passed", "scored", "bleed", "at", "error")}
            except Exception as e:
                kb = {"alive": False, "error": str(e)[:120]}
            break
    out["kb_sync"] = kb

    # latest regression verdict — รัน infra-fail ไม่ใช่ verdict (SCRUM-57)
    try:
        import psycopg2
        conn = psycopg2.connect(host=os.getenv("TOKEN_DB_HOST", "host.docker.internal"),
                                port=int(os.getenv("TOKEN_DB_PORT", "5432")),
                                dbname=os.getenv("TOKEN_DB_NAME", "olympus"),
                                user=os.getenv("TOKEN_DB_USER", "postgres"),
                                password=os.getenv("TOKEN_DB_PASSWORD", "secretpassword"),
                                connect_timeout=4)
        try:
            with conn, conn.cursor() as cur:
                # the chip shows wall-clock time like every other panel (it read UTC: "22:22" for a 05:22 run)
                cur.execute("SET TIME ZONE %s", (os.getenv("DASHBOARD_TZ", "Asia/Bangkok"),))
                cur.execute("SELECT run_id, total, passed, failed, started_at FROM test_runs "
                            "WHERE NOT infra_failure ORDER BY started_at DESC LIMIT 1")
                row = cur.fetchone()
                if row:
                    cur.execute("SELECT count(*) FROM test_runs "
                                "WHERE infra_failure AND started_at > %s", (row[4],))
                    newer_infra = cur.fetchone()[0]
                    out["tests"] = {"run_id": row[0], "total": row[1], "passed": row[2],
                                    "failed": row[3], "started_at": str(row[4])[:19],
                                    "newer_infra_fails": newer_infra}
        finally:
            conn.close()
    except Exception as e:
        out["tests"] = {"error": str(e)[:120]}
    return out


@app.post("/webhooks/github")
async def github_webhook(request: Request):
    """PR merged → emit 'code.merged' → auto-triggers Hermes deploy (the entry auto-trigger)."""
    body = await request.json()
    pr = body.get("pull_request", {})
    if body.get("action") == "closed" and pr.get("merged"):
        import re
        text = f"{pr.get('title', '')} {pr.get('head', {}).get('ref', '')} {pr.get('body', '')}"
        from core.ticket_key import TICKET_KEY
        m = re.search(TICKET_KEY, text)
        if m:
            evt = BUS.emit(make_event("code.merged", {"issue_key": m.group(0)}))
            return {"triggered": "code.merged", "issue_key": m.group(0), "event_id": evt["id"]}
        return {"ignored": "merged PR but no ticket key found"}
    return {"ignored": f"action={body.get('action')} merged={pr.get('merged')}"}
