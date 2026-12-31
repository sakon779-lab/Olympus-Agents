"""No-LLM gate: one place to look (OLY-65) — /monitor, /cards, /trace/<KEY>, /dashboards.

**Why (31 Dec 2026).** A person reviewing Olympus opened three things: /monitor (live), Grafana
(tokens, QA, perf, vulnerabilities) and per-card trace pages that existed only as files. Now the
gateway serves all of it behind one tab bar, the card list is ONE definition (`a2a/cards.py`) that the
gateway and the KB sync round both read, and the price formula is one function the token panels and
the trace page share.

    python evals/test_cards_hub.py
"""
import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from fastapi.testclient import TestClient  # noqa: E402

import a2a.gateway as g  # noqa: E402
from a2a import cards as C  # noqa: E402
from tools import trace_card as tc  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


RATES = {"m": {"in": 0.15, "cached_in": 0.003, "out": 0.6}}
UTC = dt.timezone.utc

print("1. one price formula")
check("fresh + cached + output at the rate", abs(C.price("m", 1_000_000, 400_000, 100_000, RATES)
                                                  - (0.6 * 0.15 + 0.4 * 0.003 + 0.1 * 0.6)) < 1e-12)
check("no rate = None, never a guess", C.price("other", 10, 0, 10, RATES) is None)
check("the trace page uses it", tc.price({"model": "m", "input": 1_000_000, "cached": 0, "output": 0}, RATES) == 0.15)

print("2. the card list: what the chain worked on, per card, newest first, retired projects out")
cost = C.costs([("ONODE-1", "m", 10, 2_000_000, 1_000_000, 50_000, dt.datetime(2026, 12, 30, 5, tzinfo=UTC)),
                ("ONODE-1", "other", 2, 100, 0, 10, dt.datetime(2026, 12, 29, tzinfo=UTC)),
                ("SOB2-3", "m", 1, 10, 0, 1, dt.datetime(2026, 11, 1, tzinfo=UTC)),
                ("not a key", "m", 1, 10, 0, 1, dt.datetime(2026, 11, 1, tzinfo=UTC))], RATES)
check("calls and tokens add up across models", cost["ONODE-1"]["calls"] == 12 and cost["ONODE-1"]["tokens"] == 2_050_110)
check("an unpriced model is named, the priced part kept", cost["ONODE-1"]["unpriced"] == ["other"]
      and abs(cost["ONODE-1"]["usd"] - C.price("m", 2_000_000, 1_000_000, 50_000, RATES)) < 1e-12)
tests = {"ONODE-2": {"cases": 5, "pass": 4, "fail": 1, "last_run": "2026-12-31T01:00:00"}}
rows = C.merge(cost, tests, {"ONODE-1": {"summary": "buy", "status": "Done"}}, retired=["SOB2"])
keys = [r["key"] for r in rows]
check("cards with LLM calls or test cases are listed", set(keys) == {"ONODE-1", "ONODE-2"}, str(keys))
check("a retired project and a non-key are left out", "SOB2-3" not in keys and "not a key" not in keys)
check("newest activity first", keys[0] == "ONODE-2", str(keys))
check("a card's fields come through", rows[1]["summary"] == "buy" and rows[1]["status"] == "Done" and rows[0]["fail"] == 1)

check("both stores' times end up as UTC ISO (a +07:00 Postgres time, a naive Neo4j time with nanoseconds)",
      C.utc_iso(dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=7)))) == "2026-12-31T05:00:00+00:00"
      and C.utc_iso("2026-12-30T22:22:40.123456789") == "2026-12-30T22:22:40+00:00")
mixed = C.merge({"P-1": {"calls": 1, "last": C.utc_iso(dt.datetime(2026, 12, 31, 3, tzinfo=dt.timezone(dt.timedelta(hours=7))))}},
                {"P-2": {"cases": 1, "last_run": "2026-12-30T22:00:00.5"}}, {})
check("newest first across stores (22:00 UTC beats 03:00+07:00 = 20:00 UTC)", [r["key"] for r in mixed] == ["P-2", "P-1"],
      str([(r["key"], r["last"]) for r in mixed]))

print("3. stale pages: missing, or older than the card's newest activity")
now = dt.datetime(2026, 12, 31, 6, tzinfo=UTC).timestamp()
cards = [{"key": "A-1", "last": "2026-12-31T07:00:00+00:00"}, {"key": "A-2", "last": "2026-12-31T05:00:00+00:00"},
         {"key": "A-3", "last": "2026-12-30T00:00:00"}, {"key": "A-4", "last": ""}]
mt = {"A-1": now, "A-2": now, "A-3": now}
out = tc.stale(cards, lambda k: mt.get(k))
check("newer activity → rewrite; older → keep; a naive Neo4j time is read as UTC; missing → write",
      out == ["A-1", "A-4"], str(out))

print("4. the gateway serves every page behind one tab bar")
cl = TestClient(g.app)
for path in ("/home", "/monitor", "/cards", "/dashboards"):
    r = cl.get(path)
    body = r.text
    check(f"{path} answers with the tab bar and the one theme", r.status_code == 200 and 'href="/cards"' in body
          and 'href="/dashboards"' in body and 'href="/monitor"' in body and 'href="/home"' in body
          and '<link rel="stylesheet" href="/theme.css">' in body and ":root{" not in body, str(r.status_code))
r = cl.get("/theme.css")
check("/theme.css is served as CSS", r.status_code == 200 and "text/css" in r.headers.get("content-type", "")
      and "--accent:" in r.text)

r = cl.get("/", headers={"accept": "text/html,application/xhtml+xml"}, follow_redirects=False)
check("a browser at the root is sent to the home page (OLY-66)", r.status_code == 307 and r.headers.get("location") == "/home",
      str(r.status_code))
r = cl.get("/", headers={"accept": "application/json"})
check("a program at the root still gets the JSON service card", r.status_code == 200
      and r.json().get("service") == "Olympus A2A Gateway" and "/cards" in r.json().get("endpoints", []))

print("5. /trace/<KEY> serves the page the host wrote; a missing one says how to make it")
root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "logs", "trace"))
with open(os.path.join(root, "logs", "trace", "ONODE-9.html"), "w", encoding="utf-8") as f:
    f.write("<!doctype html><title>ONODE-9 — traceability</title>")
real_roots = g._state_roots
g._state_roots = lambda: (root,)
try:
    r = cl.get("/trace/onode-9")
    check("an existing page is served (key case-folded)", r.status_code == 200 and "ONODE-9 — traceability" in r.text)
    r = cl.get("/trace/ONODE-10")
    check("a missing page is 404 and names the command", r.status_code == 404 and "tools.trace_card ONODE-10" in r.text)
    check("a key that is not a card key reads no file",
          g._trace_file("../../etc/passwd") is None and g._trace_file("ONODE-9/../x") is None
          and g._trace_file("ONODE-9") is not None)
    real_load = C.load
    C.load = lambda pg, session, rates, retired=(): [{"key": "ONODE-9", "project": "ONODE"}, {"key": "ONODE-10", "project": "ONODE"}]
    try:
        d = cl.get("/cards/data").json()
    finally:
        C.load = real_load
    have = {c["key"]: c["trace"] for c in d.get("cards", [])}
    check("trace flag per card", have == {"ONODE-9": True, "ONODE-10": False}, str(d)[:300])
finally:
    g._state_roots = real_roots

print("6. /dashboards/data reads the dashboards and jobs from their own files when Jenkins does not answer")
os.environ["JENKINS_INTERNAL_URL"] = "http://127.0.0.1:9"
try:
    d = cl.get("/dashboards/data").json()
finally:
    os.environ.pop("JENKINS_INTERNAL_URL", None)
titles = {x["title"] for x in d.get("dashboards", [])}
check("every provisioned Grafana dashboard is listed", {"Agent Token Usage", "Vulnerabilities"} <= titles, str(titles))
check("the host jobs come from jenkins/host/jobs", d.get("jobs_from") == "files"
      and any(j["name"] == "Olympus-KB-Sync" for j in d.get("jobs", [])), str(d.get("jobs")))
html = open(os.path.join(os.path.dirname(g.__file__), "dashboards.html"), encoding="utf-8").read()
check("the page keeps no list of its own (descriptions come from the dashboard JSON)", "ABOUT" not in html)

print()
if FAILS:
    print(f"❌ {len(FAILS)} failed: {FAILS}")
    sys.exit(1)
print("✅ all passed")
