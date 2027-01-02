"""Who may look at the gateway, and who may change anything through it (OLY-71, 2 Jan 2027).

The gateway's port 8100 is published on the LAN and every page and POST answered anyone who
could reach it — fine for one person on one laptop, not for a team. Sign-in is GitHub (the user's
choice): a GitHub App or OAuth App's web flow, used only to learn WHO the person is (GET /user).
No GitHub token is kept; the gateway issues its own signed session cookie.

Roles
  operator  GATEWAY_OPERATORS (GitHub logins, comma-separated) — may POST (emit events, clear the
            monitor). Everything they change is written to logs/gateway/audit.jsonl.
  viewer    GATEWAY_VIEWERS — reads every page. "*" = anyone with a GitHub account who signs in
            (not the default: an empty list admits the operators only).
  service   a program (Apollo's get_olympus_status reads /home/data from the host) sends
            `Authorization: Bearer <GATEWAY_SERVICE_TOKEN>` — viewer rights, never operator.

Switched on by GATEWAY_AUTH=github (the default once GATEWAY_GITHUB_CLIENT_ID is set). GATEWAY_AUTH=
github without a client id or secret refuses to start — a login that cannot work is not "off".
A state-changing request must come from the gateway's own pages (Origin/Referer = this host), and
the GitHub webhook must carry a valid X-Hub-Signature-256 (GATEWAY_WEBHOOK_SECRET; none set = every
webhook refused while auth is on). `evals/test_gateway_auth.py`.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Optional
from urllib.parse import quote, urlencode, urlparse

logger = logging.getLogger("A2A.auth")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SESSION_COOKIE = "olympus_session"
STATE_COOKIE = "olympus_oauth_state"
SESSION_S = int(os.getenv("GATEWAY_SESSION_HOURS", "12")) * 3600
STATE_S = 600
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
# open without a session: the container's healthcheck, the sign-in itself, the look of the sign-in
# page. The webhook has its own proof (a signature).
OPEN_PATHS = ("/health", "/auth/", "/theme.css")
WEBHOOK = "/webhooks/github"
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"


def _list(name: str) -> set:
    return {x.strip().lower() for x in (os.getenv(name) or "").split(",") if x.strip()}


class Config:
    def __init__(self):
        self.client_id = (os.getenv("GATEWAY_GITHUB_CLIENT_ID") or "").strip()
        self.client_secret = (os.getenv("GATEWAY_GITHUB_CLIENT_SECRET") or "").strip()
        mode = (os.getenv("GATEWAY_AUTH") or ("github" if self.client_id else "off")).strip().lower()
        if mode not in ("github", "off"):
            raise ValueError(f"GATEWAY_AUTH={mode!r} — expected 'github' or 'off'")
        self.on = mode == "github"
        if self.on and not (self.client_id and self.client_secret):
            raise ValueError("GATEWAY_AUTH=github needs GATEWAY_GITHUB_CLIENT_ID and GATEWAY_GITHUB_CLIENT_SECRET")
        self.operators = _list("GATEWAY_OPERATORS")
        self.viewers = _list("GATEWAY_VIEWERS")
        if self.on and not self.operators:
            raise ValueError("GATEWAY_AUTH=github needs GATEWAY_OPERATORS (at least one GitHub login)")
        self.service_token = (os.getenv("GATEWAY_SERVICE_TOKEN") or "").strip()
        self.webhook_secret = (os.getenv("GATEWAY_WEBHOOK_SECRET") or "").strip()
        secret = (os.getenv("GATEWAY_SESSION_SECRET") or "").strip()
        if self.on and not secret:
            logger.warning("GATEWAY_SESSION_SECRET is not set — a random one is used; every sign-in ends "
                           "when the gateway restarts")
        self.session_key = (secret or secrets.token_hex(32)).encode()
        self.public_url = (os.getenv("GATEWAY_PUBLIC_URL") or "").rstrip("/")

    def role_of(self, login: str) -> str:
        """'operator' | 'viewer' | '' (not admitted)."""
        login = (login or "").strip().lower()
        if not login:
            return ""
        if login in self.operators:
            return "operator"
        if "*" in self.viewers or login in self.viewers:
            return "viewer"
        return ""


# ------------------------------------------------------------------ signed values

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(cfg: Config, data: dict, ttl_s: int) -> str:
    body = _b64(json.dumps(dict(data, exp=int(time.time()) + ttl_s), separators=(",", ":")).encode())
    mac = _b64(hmac.new(cfg.session_key, body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def unsign(cfg: Config, token: str) -> Optional[dict]:
    try:
        body, mac = (token or "").split(".", 1)
        want = _b64(hmac.new(cfg.session_key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, want):
            return None
        data = json.loads(_unb64(body))
        return data if isinstance(data, dict) and int(data.get("exp", 0)) > time.time() else None
    except Exception:  # noqa: BLE001 — anything malformed is simply not a session
        return None


# ------------------------------------------------------------------ audit

def audit(entry: dict) -> None:
    path = os.path.join(os.getenv("GATEWAY_AUDIT_DIR") or os.path.join(ROOT, "logs", "gateway"), "audit.jsonl")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, **entry), ensure_ascii=False) + "\n")
    except OSError as e:
        logger.error(f"audit log not written: {e}")


# ------------------------------------------------------------------ checks

def safe_next(nxt: str) -> str:
    """Only a path on this gateway — never another site (an open redirect after sign-in)."""
    nxt = (nxt or "/home").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or "://" in nxt:
        return "/home"
    return nxt


def same_origin(headers, host: str) -> bool:
    """A state-changing request came from the gateway's own pages: Origin (else Referer) names
    this host. Neither header = refused (a browser always sends Origin on a cross-site POST)."""
    src = headers.get("origin") or headers.get("referer") or ""
    if not src or src == "null":
        return False
    return (urlparse(src).netloc or "").lower() == (host or "").lower()


def webhook_ok(cfg: Config, body: bytes, signature: str) -> bool:
    if not cfg.webhook_secret or not (signature or "").startswith("sha256="):
        return False
    want = "sha256=" + hmac.new(cfg.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, want)


def who(cfg: Config, request) -> Optional[dict]:
    """{'login', 'role'} of the request, or None."""
    auth = request.headers.get("authorization") or ""
    if cfg.service_token and auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip(), cfg.service_token):
        return {"login": "service", "role": "service"}
    data = unsign(cfg, request.cookies.get(SESSION_COOKIE, ""))
    if not data:
        return None
    role = cfg.role_of(data.get("login", ""))      # re-read: removing someone from .env takes effect at once
    return {"login": data["login"], "role": role} if role else None


def _callback_url(cfg: Config, request) -> str:
    base = cfg.public_url or f"{request.url.scheme}://{request.headers.get('host')}"
    return f"{base}/auth/callback"


# ------------------------------------------------------------------ wiring

def install(app, cfg: Config = None, fetch=None) -> Config:
    """Add the sign-in routes and the guard to a FastAPI app. `fetch(code, redirect_uri)` → GitHub
    login (evals pass a fake; the real one talks to GitHub)."""
    from fastapi import Request
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

    cfg = cfg or Config()
    fetch = fetch or _github_login
    app.state.auth = cfg
    if not cfg.on:
        logger.warning("gateway sign-in is OFF (GATEWAY_AUTH=off or no GATEWAY_GITHUB_CLIENT_ID) — "
                       "every page and POST answers anyone who can reach port 8100")

    def _secure(request) -> bool:
        return request.url.scheme == "https" or (cfg.public_url or "").startswith("https://")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not cfg.on:
            return await call_next(request)
        path = request.url.path
        ip = request.client.host if request.client else ""
        if path == WEBHOOK:
            body = await request.body()
            if not webhook_ok(cfg, body, request.headers.get("x-hub-signature-256", "")):
                audit({"who": "", "role": "", "method": request.method, "path": path, "status": 401,
                       "ip": ip, "why": "webhook signature missing or wrong"})
                return JSONResponse({"error": "webhook signature missing or wrong"}, status_code=401)
            return await call_next(request)
        if any(path == p or path.startswith(p) for p in OPEN_PATHS):
            return await call_next(request)
        person = who(cfg, request)
        if not person:
            if request.method == "GET" and "text/html" in (request.headers.get("accept") or ""):
                nxt = path + (f"?{request.url.query}" if request.url.query else "")
                return RedirectResponse(f"/auth/login?next={quote(nxt)}", status_code=302)
            return JSONResponse({"error": "sign in first", "login": "/auth/login"}, status_code=401)
        request.state.user = person
        if request.method in MUTATING:
            why = ""
            if person["role"] != "operator":
                why = f"{person['role']} may only read"
            elif not same_origin(request.headers, request.headers.get("host", "")):
                why = "not sent from the gateway's own page"
            if why:
                audit({"who": person["login"], "role": person["role"], "method": request.method,
                       "path": path, "status": 403, "ip": ip, "why": why})
                return JSONResponse({"error": why}, status_code=403)
            resp = await call_next(request)
            audit({"who": person["login"], "role": person["role"], "method": request.method,
                   "path": path, "status": resp.status_code, "ip": ip})
            return resp
        return await call_next(request)

    @app.get("/auth/login")
    def login(request: Request, next: str = "/home"):  # noqa: A002
        if not cfg.on:
            return RedirectResponse(safe_next(next), status_code=302)
        state = secrets.token_urlsafe(24)
        url = AUTHORIZE_URL + "?" + urlencode({"client_id": cfg.client_id, "state": state,
                                                "redirect_uri": _callback_url(cfg, request),
                                                "allow_signup": "false"})
        resp = RedirectResponse(url, status_code=302)
        resp.set_cookie(STATE_COOKIE, sign(cfg, {"s": state, "next": safe_next(next)}, STATE_S),
                        max_age=STATE_S, httponly=True, samesite="lax", secure=_secure(request))
        return resp

    @app.get("/auth/callback")
    def callback(request: Request, code: str = "", state: str = ""):
        ip = request.client.host if request.client else ""
        st = unsign(cfg, request.cookies.get(STATE_COOKIE, ""))
        if not cfg.on or not st or not state or not hmac.compare_digest(str(st.get("s")), state) or not code:
            audit({"who": "", "role": "", "method": "GET", "path": "/auth/callback", "status": 400,
                   "ip": ip, "why": "sign-in state missing or wrong"})
            return HTMLResponse(_page("เข้าสู่ระบบไม่สำเร็จ", "ลิงก์เข้าสู่ระบบหมดอายุหรือไม่ได้มาจากหน้านี้ — "
                                      "<a href='/auth/login'>ลองใหม่</a>"), status_code=400)
        try:
            login_name = fetch(code, _callback_url(cfg, request), cfg)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"GitHub sign-in failed: {e}")
            return HTMLResponse(_page("เข้าสู่ระบบไม่สำเร็จ", "GitHub ไม่ตอบ — <a href='/auth/login'>ลองใหม่</a>"),
                                status_code=502)
        role = cfg.role_of(login_name)
        audit({"who": login_name, "role": role, "method": "GET", "path": "/auth/callback",
               "status": 200 if role else 403, "ip": ip, "why": "" if role else "not on the gateway's list"})
        if not role:
            resp = HTMLResponse(_page("ไม่มีสิทธิ์เข้า", f"บัญชี GitHub <b>{_esc(login_name)}</b> ยังไม่อยู่ในรายชื่อของ "
                                      f"gateway นี้ ขอให้ผู้ดูแลเพิ่มชื่อใน GATEWAY_VIEWERS"), status_code=403)
        else:
            resp = RedirectResponse(safe_next(st.get("next")), status_code=302)
            resp.set_cookie(SESSION_COOKIE, sign(cfg, {"login": login_name}, SESSION_S), max_age=SESSION_S,
                            httponly=True, samesite="lax", secure=_secure(request))
        resp.delete_cookie(STATE_COOKIE)
        return resp

    @app.get("/auth/logout")
    def logout(request: Request):
        person = who(cfg, request)
        if person:
            audit({"who": person["login"], "role": person["role"], "method": "GET", "path": "/auth/logout",
                   "status": 200, "ip": request.client.host if request.client else ""})
        resp = HTMLResponse(_page("ออกจากระบบแล้ว", "<a href='/auth/login'>เข้าสู่ระบบอีกครั้ง</a>"))
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @app.get("/auth/me")
    def me(request: Request):
        if not cfg.on:
            return {"auth": "off", "login": None, "role": "operator"}
        person = who(cfg, request)
        return {"auth": "github", **person} if person else JSONResponse({"auth": "github", "login": None}, status_code=401)

    return cfg


def _github_login(code: str, redirect_uri: str, cfg: Config) -> str:
    """Trade the one-time code for a token, ask GitHub who it belongs to, forget the token."""
    import requests
    r = requests.post(TOKEN_URL, data={"client_id": cfg.client_id, "client_secret": cfg.client_secret,
                                       "code": code, "redirect_uri": redirect_uri},
                      headers={"Accept": "application/json"}, timeout=20)
    token = (r.json() or {}).get("access_token") if r.ok else None
    if not token:
        raise RuntimeError(f"no token from GitHub (HTTP {r.status_code}: {(r.json() or {}).get('error', '')})")
    u = requests.get(USER_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                     timeout=20)
    u.raise_for_status()
    login_name = (u.json() or {}).get("login") or ""
    if not login_name:
        raise RuntimeError("GitHub answered without a login")
    return login_name


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='th'><head><meta charset='utf-8'><title>{_esc(title)} · Olympus</title>"
            f"<link rel='stylesheet' href='/theme.css'></head><body><main style='max-width:36rem;margin:12vh auto;"
            f"padding:0 1.5rem'><h1>{_esc(title)}</h1><p>{body}</p></main></body></html>")
