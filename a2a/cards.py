"""Which cards the chain has worked on, and what each cost — ONE definition for every reader (OLY-65).

Read by the gateway's /cards page (inside the slim container: only psycopg2 and neo4j, no core/)
and by `tools.trace_card --refresh` on the host, which keeps the per-card trace pages fresh. A
second copy of this list would drift the way Olympus's second lists always have.

A card is on the list when the chain spent LLM calls on it (agent_token_usage) or the KB holds test
cases for it, its key looks like a Jira key, and its project is not retired (KB_RETIRED_PROJECTS).
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Dict, Iterable, List, Optional

_KEY = re.compile(r"^([A-Z][A-Z0-9]*)-\d+$")


def price(model: str, inp: int, cached: int, out: int, rates: Dict) -> Optional[float]:
    """USD at the configured $/1M rate: fresh input + cached input + output. None = no rate (never
    guessed). The one price formula — the gateway's token panels and the trace page use it."""
    r = (rates or {}).get(model)
    if not r:
        return None
    fresh = max(int(inp or 0) - int(cached or 0), 0)
    return (fresh / 1e6 * float(r.get("in", 0)) + int(cached or 0) / 1e6 * float(r.get("cached_in", r.get("in", 0)))
            + int(out or 0) / 1e6 * float(r.get("out", 0)))


COST_SQL = ("SELECT issue_key, model, count(*), COALESCE(sum(input_tokens),0), COALESCE(sum(cached_input_tokens),0), "
            "COALESCE(sum(output_tokens),0), max(ts) FROM agent_token_usage "
            "WHERE issue_key IS NOT NULL AND issue_key <> '' GROUP BY 1, 2")

TESTS_CYPHER = """
MATCH (tc:TestCase)-[:VALIDATES]->(t:Ticket)
RETURN t.id AS key, count(tc) AS cases,
       sum(CASE WHEN tc.last_status = 'PASS' THEN 1 ELSE 0 END) AS pass,
       sum(CASE WHEN tc.last_status = 'FAIL' THEN 1 ELSE 0 END) AS fail,
       toString(max(tc.last_run_at)) AS last_run
"""

TICKETS_CYPHER = "MATCH (t:Ticket) WHERE t.id IN $keys RETURN t.id AS key, t.summary AS summary, t.status AS status, t.type AS type"

PROJECTS_CYPHER = "MATCH (t:Ticket) RETURN t.id AS key"


def kb_projects(keys: Iterable[str], retired: Iterable[str] = ()) -> Dict[str, int]:
    """Every project the KB holds cards of → how many (Jira-shaped keys, retired projects left out).
    A project's picker is the KB's projects, not only the chain's: MVPIT's and WM's cards were built
    by other sessions, so none of them is on the card list, and the picker had left both out."""
    gone = {p.strip().upper() for p in retired if p and p.strip()}
    out: Dict[str, int] = {}
    for key in keys:
        m = _KEY.match(key or "")
        if m and m.group(1) not in gone:
            out[m.group(1)] = out.get(m.group(1), 0) + 1
    return out


def utc_iso(ts) -> str:
    """One time format for both stores: Postgres hands back aware datetimes in the session's zone,
    the KB stores naive UTC strings (Neo4j toString, nanoseconds and all). Both → 'YYYY-MM-DDTHH:MM:SS+00:00',
    so the newest-first order and the browser's local time are right."""
    if not ts:
        return ""
    if isinstance(ts, _dt.datetime):
        t = ts
    else:
        raw = str(ts).replace("Z", "+00:00")
        m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?([+-]\d\d:\d\d)?$", raw)
        if not m:
            return str(ts)
        t = _dt.datetime.fromisoformat(m.group(1) + (m.group(3) or ""))
    t = t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)
    return t.astimezone(_dt.timezone.utc).isoformat(timespec="seconds")


def costs(rows: Iterable, rates: Dict) -> Dict[str, Dict]:
    """COST_SQL rows → key: {calls, tokens, usd (priced part), unpriced [models], last}."""
    out: Dict[str, Dict] = {}
    for key, model, calls, inp, cached, outp, last in rows:
        c = out.setdefault(key, {"calls": 0, "tokens": 0, "usd": None, "unpriced": [], "last": ""})
        c["calls"] += int(calls)
        c["tokens"] += int(inp) + int(outp)
        usd = price(model, inp, cached, outp, rates)
        if usd is None:
            c["unpriced"] = sorted(set(c["unpriced"]) | {model})
        else:
            c["usd"] = (c["usd"] or 0.0) + usd
        c["last"] = max(c["last"], utc_iso(last))
    return out


def merge(cost: Dict[str, Dict], tests: Dict[str, Dict], tickets: Dict[str, Dict],
          retired: Iterable[str] = ()) -> List[Dict]:
    """One row per card, newest activity first."""
    gone = {p.strip().upper() for p in retired if p and p.strip()}
    rows = []
    for key in set(cost) | set(tests):
        m = _KEY.match(key or "")
        if not m or m.group(1) in gone:
            continue
        c, t, k = cost.get(key) or {}, tests.get(key) or {}, tickets.get(key) or {}
        last = max(c.get("last") or "", utc_iso(t.get("last_run")))
        rows.append({"key": key, "project": m.group(1), "summary": k.get("summary") or "",
                     "status": k.get("status") or "", "type": k.get("type") or "",
                     "cases": int(t.get("cases") or 0), "pass": int(t.get("pass") or 0), "fail": int(t.get("fail") or 0),
                     "last_run": utc_iso(t.get("last_run")), "calls": c.get("calls", 0), "tokens": c.get("tokens", 0),
                     "usd": c.get("usd"), "unpriced": c.get("unpriced", []), "last": last})
    return sorted(rows, key=lambda r: (r["last"], r["key"]), reverse=True)


def load(pg_conn, neo4j_session, rates: Dict, retired: Iterable[str] = ()) -> List[Dict]:
    """The list from the live stores. Either store may be None (that half is simply empty)."""
    cost: Dict[str, Dict] = {}
    if pg_conn is not None:
        with pg_conn.cursor() as cur:
            cur.execute(COST_SQL)
            cost = costs(cur.fetchall(), rates)
    tests: Dict[str, Dict] = {}
    tickets: Dict[str, Dict] = {}
    if neo4j_session is not None:
        tests = {r["key"]: dict(r) for r in neo4j_session.run(TESTS_CYPHER)}
        keys = sorted(set(cost) | set(tests))
        tickets = {r["key"]: dict(r) for r in neo4j_session.run(TICKETS_CYPHER, keys=keys)}
    return merge(cost, tests, tickets, retired)
