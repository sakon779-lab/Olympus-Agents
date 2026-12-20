# -*- coding: utf-8 -*-
"""The deploy smoke sends a read's query parameters even when the contract names them only in prose
(ONODE-86, 20 Dec 2026).

The endpoint was `GET /passes/{id}/cancellation` with no `?plate=` in its path; the contract's errors
and edge cases all said "the plate query parameter". The smoke read query names from the path only,
sent the GET bare, got the contract's own 400 'plate is required' and halted a correct deploy.
A real local HTTP server answers like the app; no LLM, no git, no database.
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hermes"
import agents.hermes.agent as he  # noqa: E402
from core.tools import apollo_client as ac  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


SEEN = []


class App(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        SEEN.append((u.path, q))
        plate = (q.get("plate") or [""])[0].strip()
        if u.path != "/passes/7/cancellation":
            code, body = 404, {"detail": "pass not found"}
        elif not plate:
            code, body = 400, {"detail": "plate is required"}
        elif plate != "กข 1234":
            code, body = 404, {"detail": "pass not found"}
        else:
            code, body = 200, {"pass_id": 7, "reason": "ขายรถแล้ว", "cancelled_at": "2026-03-15T08:30:00.000Z"}
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), App)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"

# ONODE-86's contract as published, cut to what the smoke reads
ONODE86 = {
    "endpoints": [{"method": "GET", "path": "/passes/{id}/cancellation", "request": {},
                   "success": {"status": 200, "body": "object of {pass_id, reason, cancelled_at}"}}],
    "request": {},
    "worked_examples": [
        {"input": {"id": "7", "plate": "กข 1234", "pass_exists": True, "stored_plate": "กข 1234",
                   "cancellation": {"reason": "ขายรถแล้ว", "cancelled_at": "2026-03-15T08:30:00.000Z"}},
         "expected": {"pass_id": 7, "reason": "ขายรถแล้ว", "cancelled_at": "2026-03-15T08:30:00.000Z"}}],
    "error_contract": [{"condition": "the plate query parameter is missing, empty, or blank after trim",
                        "status": 400, "body": {"detail": "plate is required"}}],
    "edge_cases": ["plate query parameter absent entirely -> 400 'plate is required'",
                   "plate query parameter present but empty ('?plate=') -> 400 'plate is required'"],
}

print("== 1. the names a contract gives query parameters in prose ==")
check("'plate query parameter' and '?plate=' name plate once",
      he._query_names_in_text(ONODE86) == ["plate"], he._query_names_in_text(ONODE86))
check("'the query parameter' names nothing", he._query_names_in_text({"x": "the query parameter is read"}) == [])
check("'?from=…&to=…' names both", he._query_names_in_text({"x": "GET /r?from=a&to=b"}) == ["from", "to"])

_o = (ac.get_design_contract, he._run_qa_sql)
he._run_qa_sql = lambda cfg, ws, stmts: []
try:
    print("\n== 2. ONODE-86's smoke against an app that answers like the real one ==")
    ac.get_design_contract = lambda key: ONODE86
    SEEN.clear()
    ok, rep = he._smoke_test("ONODE-86", {"url": URL}, ".")
    check("the GET carries plate from the happy example and the deploy passes", ok, rep)
    check("only the parameter the contract names is sent (no example state as query)",
          SEEN and set(SEEN[-1][1]) == {"plate"}, SEEN)

    print("\n== 3. a POST is untouched: its prose parameters are not moved into the query ==")
    POST = dict(ONODE86, endpoints=[dict(ONODE86["endpoints"][0], method="POST")])
    ac.get_design_contract = lambda key: POST
    SEEN.clear()
    he._smoke_test("ONODE-86", {"url": URL}, ".")
    check("no GET was sent for a POST endpoint", not SEEN, SEEN)

    print("\n== 4. a path that declares its query still decides alone ==")
    DECL = dict(ONODE86, endpoints=[dict(ONODE86["endpoints"][0], path="/passes/{id}/cancellation?plate=")])
    ac.get_design_contract = lambda key: DECL
    SEEN.clear()
    ok, rep = he._smoke_test("ONODE-86", {"url": URL}, ".")
    check("declared ?plate= is filled from the example as before", ok and set(SEEN[-1][1]) == {"plate"}, rep)
finally:
    ac.get_design_contract, he._run_qa_sql = _o
    srv.shutdown()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
