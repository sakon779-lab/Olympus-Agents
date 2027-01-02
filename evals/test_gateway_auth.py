# -*- coding: utf-8 -*-
"""Gateway sign-in (OLY-71, a2a/auth.py). No network: GitHub's answer is a fake `fetch`.

  1. configuration: off without a client id; github without a secret / operators refuses to start
  2. no session: a page → the sign-in, an API → 401; /health and /auth/* stay open
  3. the sign-in: state cookie checked, next kept on this site only, the session cookie is signed
  4. roles: operator POSTs, viewer reads only, a stranger is refused, removing a name ends the session
  5. CSRF: an operator's POST from another origin (or none) is refused
  6. a program reads with the service token, never writes
  7. the webhook needs a valid signature
  8. every change, refusal and sign-in is in the audit log
  9. the real gateway installs it
"""
import hashlib
import hmac
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["GATEWAY_AUDIT_DIR"] = tempfile.mkdtemp(prefix="gw_audit_")
for k in list(os.environ):
    if k.startswith("GATEWAY_") and k != "GATEWAY_AUDIT_DIR":
        del os.environ[k]

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import a2a.auth as auth  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:600])


def env(**kw):
    for k in list(os.environ):
        if k.startswith("GATEWAY_") and k != "GATEWAY_AUDIT_DIR":
            del os.environ[k]
    os.environ.update({f"GATEWAY_{k}": v for k, v in kw.items()})


def audit_rows():
    p = os.path.join(os.environ["GATEWAY_AUDIT_DIR"], "audit.jsonl")
    return [json.loads(x) for x in open(p, encoding="utf-8")] if os.path.exists(p) else []


print("== 1. configuration ==")
env()
check("no client id = off", not auth.Config().on)
env(AUTH="github")
try:
    auth.Config(); check("github without a client id refuses to start", False)
except ValueError:
    check("github without a client id refuses to start", True)
env(GITHUB_CLIENT_ID="id", GITHUB_CLIENT_SECRET="s")
try:
    auth.Config(); check("github without operators refuses to start", False)
except ValueError:
    check("github without operators refuses to start", True)
env(AUTH="maybe")
try:
    auth.Config(); check("an unknown mode is loud", False)
except ValueError:
    check("an unknown mode is loud", True)

env(GITHUB_CLIENT_ID="cid", GITHUB_CLIENT_SECRET="sec", OPERATORS="Sakon779-Lab", VIEWERS="friend",
    SESSION_SECRET="k" * 32, SERVICE_TOKEN="svc-token", WEBHOOK_SECRET="hook")
cfg = auth.Config()
check("a client id turns it on", cfg.on)
check("roles by login, case-insensitive", cfg.role_of("sakon779-lab") == "operator" and cfg.role_of("FRIEND") == "viewer"
      and cfg.role_of("stranger") == "")

app = FastAPI()
seen = {"events": 0, "hook": b""}


@app.get("/home")
def home():
    return {"ok": True}


@app.get("/home/data")
def home_data():
    return {"data": 1}


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/events")
def post_events():
    seen["events"] += 1
    return {"accepted": True}


@app.post("/webhooks/github")
async def hook(request: Request):
    seen["hook"] = await request.body()
    return {"got": len(seen["hook"])}


LOGINS = {"c-op": "sakon779-lab", "c-view": "friend", "c-x": "stranger"}
auth.install(app, cfg, fetch=lambda code, redirect, c: LOGINS[code])
HOST = "testserver"


def client():
    return TestClient(app, base_url=f"http://{HOST}")


def sign_in(c, code, nxt="/home"):
    r = c.get(f"/auth/login?next={nxt}", follow_redirects=False)
    loc = r.headers["location"]
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(loc).query)
    return c.get(f"/auth/callback?code={code}&state={q['state'][0]}", follow_redirects=False), q

print("\n== 2. no session ==")
c = client()
r = c.get("/home", headers={"accept": "text/html"}, follow_redirects=False)
check("a page sends a person to sign in, keeping where they were going",
      r.status_code == 302 and r.headers["location"].startswith("/auth/login?next=/home"), (r.status_code, r.headers))
check("an API answers 401", c.get("/home/data").status_code == 401)
check("a POST answers 401", c.post("/events", headers={"origin": f"http://{HOST}"}).status_code == 401 and seen["events"] == 0)
check("/health stays open (the container's healthcheck)", c.get("/health").status_code == 200)

print("\n== 3. the sign-in ==")
c = client()
r, q = sign_in(c, "c-op", "/cards")
check("login goes to GitHub with the client id and this gateway's callback",
      q["client_id"] == ["cid"] and q["redirect_uri"] == [f"http://{HOST}/auth/callback"])
check("the callback lands where the person was going", r.status_code == 302 and r.headers["location"] == "/cards", r.headers)
check("a signed session cookie is set (HttpOnly, SameSite=Lax)",
      "olympus_session=" in r.headers.get("set-cookie", "") and "httponly" in r.headers["set-cookie"].lower()
      and "samesite=lax" in r.headers["set-cookie"].lower())
check("…and the page opens", c.get("/home/data").status_code == 200)
c2 = client()
c2.get("/auth/login", follow_redirects=False)
check("a callback whose state does not match is refused", c2.get("/auth/callback?code=c-op&state=forged").status_code == 400)
c3 = client()
check("a callback without the state cookie is refused", c3.get("/auth/callback?code=c-op&state=x").status_code == 400)
check("next may not leave this site", auth.safe_next("//evil.example/x") == "/home"
      and auth.safe_next("https://evil.example") == "/home" and auth.safe_next("/trace/ONODE-72") == "/trace/ONODE-72")
forged = client()
forged.cookies.set("olympus_session", auth.sign(cfg, {"login": "sakon779-lab"}, 60)[:-3] + "AAA")
check("a tampered session cookie is not a session", forged.get("/home/data").status_code == 401)
other = auth.Config(); other.session_key = b"other"
forged.cookies.set("olympus_session", auth.sign(other, {"login": "sakon779-lab"}, 60))
check("a cookie signed with another key is not a session", forged.get("/home/data").status_code == 401)
forged.cookies.set("olympus_session", auth.sign(cfg, {"login": "sakon779-lab"}, -5))
check("an expired session is not a session", forged.get("/home/data").status_code == 401)

print("\n== 4. roles ==")
OWN = {"origin": f"http://{HOST}"}
check("the operator may POST", c.post("/events", headers=OWN).status_code == 200 and seen["events"] == 1)
cv = client(); sign_in(cv, "c-view")
check("a viewer reads", cv.get("/home/data").status_code == 200)
check("a viewer may not POST", cv.post("/events", headers=OWN).status_code == 403 and seen["events"] == 1)
cx = client(); r, _ = sign_in(cx, "c-x")
check("a GitHub account not on the list is refused, by name", r.status_code == 403 and "stranger" in r.text)
check("…and gets no session", cx.get("/home/data").status_code == 401)
cfg.viewers = {"*"}
cx2 = client(); sign_in(cx2, "c-x")
check("GATEWAY_VIEWERS=* admits any GitHub account as a viewer", cx2.get("/home/data").status_code == 200
      and cx2.post("/events", headers=OWN).status_code == 403)
cfg.viewers = {"friend"}
check("removing a name ends that session at once", cx2.get("/home/data").status_code == 401)
check("/auth/me says who and what", c.get("/auth/me").json() == {"auth": "github", "login": "sakon779-lab", "role": "operator"})
r = c.get("/auth/logout")
check("sign-out clears the session", r.status_code == 200 and c.get("/home/data").status_code == 401)

print("\n== 5. CSRF ==")
c = client(); sign_in(c, "c-op")
n = seen["events"]
check("an operator's POST from another site is refused", c.post("/events", headers={"origin": "http://evil.example"}).status_code == 403)
check("a POST with no Origin or Referer is refused", c.post("/events").status_code == 403)
check("a Referer from this gateway's page counts", c.post("/events", headers={"referer": f"http://{HOST}/monitor"}).status_code == 200)
check("…only that one ran", seen["events"] == n + 1)

print("\n== 6. a program ==")
s = client()
check("the service token reads", s.get("/home/data", headers={"authorization": "Bearer svc-token"}).status_code == 200)
check("…never writes", s.post("/events", headers={"authorization": "Bearer svc-token", **OWN}).status_code == 403)
check("a wrong token is nobody", s.get("/home/data", headers={"authorization": "Bearer nope"}).status_code == 401)

print("\n== 7. the webhook ==")
body = json.dumps({"action": "closed"}).encode()
sig = "sha256=" + hmac.new(b"hook", body, hashlib.sha256).hexdigest()
w = client()
check("no signature = refused", w.post("/webhooks/github", content=body).status_code == 401)
check("a wrong signature = refused", w.post("/webhooks/github", content=body,
                                            headers={"x-hub-signature-256": "sha256=" + "0" * 64}).status_code == 401)
r = w.post("/webhooks/github", content=body, headers={"x-hub-signature-256": sig})
check("a valid signature passes, and the handler still reads the body", r.status_code == 200 and seen["hook"] == body, r.text)
cfg.webhook_secret = ""
check("no secret configured = every webhook refused", w.post("/webhooks/github", content=body,
                                                              headers={"x-hub-signature-256": sig}).status_code == 401)

print("\n== 8. audit ==")
rows = audit_rows()
check("the operator's POSTs are recorded with who and the status",
      any(r["who"] == "sakon779-lab" and r["method"] == "POST" and r["status"] == 200 for r in rows))
check("a viewer's refused POST is recorded with why", any(r["who"] == "friend" and r["status"] == 403 for r in rows))
check("a refused sign-in is recorded", any(r["who"] == "stranger" and r["path"] == "/auth/callback" and r["status"] == 403 for r in rows))
check("a refused webhook is recorded", any(r["path"] == "/webhooks/github" and r["status"] == 401 for r in rows))
check("no token or secret reaches the log", not any(v in json.dumps(rows) for v in ("svc-token", "k" * 32, sig)))

print("\n== 9. the gateway ==")
src = open(os.path.join(os.path.dirname(auth.__file__), "gateway.py"), encoding="utf-8").read()
check("gateway.py installs it on the app", "_install_auth(app)" in src)
env()
off = FastAPI()


@off.post("/events")
def pe():
    return {"ok": 1}


auth.install(off, auth.Config())
check("with sign-in off nothing changes", TestClient(off).post("/events").status_code == 200)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all gateway sign-in checks passed")
