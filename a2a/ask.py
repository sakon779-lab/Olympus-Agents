"""Ask Apollo from any gateway page (OLY-68, 1 Jan 2027).

    python -m a2a.ask                # serve on 127.0.0.1:8091 (ASK_PORT); the watchdog keeps it up

Why a service of its own, on the host: the gateway container holds no LLM key (on purpose), and the
gateway's port 8100 is open on the LAN. This one binds 127.0.0.1, so only a browser on this machine
reaches it — a page opened from another machine cannot spend DeepSeek money or read the KB. The page
calls it directly (CORS for the gateway's own origin only, JSON only, so another site open in the same
browser cannot post to it), one question at a time.

A question arrives with the asker's role, the page and what the page shows. Apollo gets all three:
the role's answering guide from `a2a/ask_roles.md`, the page text fenced (card and PR titles on it
were written by people outside the run). Apollo runs READ-ONLY here (APOLLO_READ_ONLY=1,
`tool.ask_read_only`): its sync tools are refused. Every question is logged to logs/ask/asked.jsonl.
"""
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.getenv("ASK_PORT") or 8091)
ORIGINS = {o.strip() for o in (os.getenv("ASK_ORIGINS") or "http://127.0.0.1:8100,http://localhost:8100").split(",")
           if o.strip()}
MAX_QUESTION = 800
MAX_CONTEXT = 6000
MAX_STEPS = int(os.getenv("ASK_MAX_STEPS") or 10)
ROLES_FILE = os.path.join(ROOT, "a2a", "ask_roles.md")
LOG = os.path.join(ROOT, "logs", "ask", "asked.jsonl")
_BUSY = threading.Lock()


def role_guides(path: str = ROLES_FILE) -> Dict[str, str]:
    """`## <role>` sections of the answering guide, read on every question (edit the file, not code)."""
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return {}
    out = {}
    for m in re.finditer(r"^## (\w+)\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S):
        out[m.group(1).strip()] = " ".join(m.group(2).split())
    return out


def compose_task(question: str, role: str = "all", page: str = "", context: str = "", project: str = "",
                 guides: Optional[Dict[str, str]] = None) -> str:
    from core.untrusted import fence
    guides = role_guides() if guides is None else guides
    guide = guides.get(role) or guides.get("all") or ""
    parts = [f"A person asked this on the Olympus gateway page {page or '(unknown)'}"
             + (f", looking at project {project}" if project else "") + ".",
             f"WHO IS ASKING ({role}): {guide}" if guide else "",
             "HOW TO ANSWER: in the language of the question (Thai if it is in Thai). The answer first, in a "
             "few short lines; then what it rests on as 🔗 references a person can open (a URL, a file:line, "
             "a card key, a PR). Use get_olympus_status for what is waiting, running or stuck now and "
             "explain_olympus for how Olympus works, get_recent_failures for test runs that failed in the past. "
             "Before you say a record does not exist, look with the tool that keeps it — the current state "
             "never shows the past. If the records do not say, say you do not know — never guess a cause. You "
             "only read here: nothing you do may change the knowledge base."]
    if context:
        parts.append("WHAT THE PAGE SHOWS NOW (the person is looking at this; use it to understand 'this', "
                     "'here', 'that card'):\n" + fence(context[:MAX_CONTEXT], "page", page or "gateway page"))
    parts.append(f"QUESTION: {question}")
    return "\n\n".join(p for p in parts if p)


def _apollo(task: str) -> str:
    os.environ["APOLLO_READ_ONLY"] = "1"
    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Apollo"
    from agents.apollo.agent import run_apollo_task
    return str(run_apollo_task(task, max_steps=MAX_STEPS) or "Apollo stopped before it could answer (see logs/apollo).")


def _log(rec: dict) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def answer(body: dict, apollo: Callable[[str], str] = None) -> tuple:
    """(status, payload) for one question — the rules, apart from HTTP."""
    q = str(body.get("question") or "").strip()
    if not q:
        return 400, {"error": "ถามอะไรสักอย่างก่อน"}
    if len(q) > MAX_QUESTION:
        return 400, {"error": f"คำถามยาวเกิน {MAX_QUESTION} ตัวอักษร"}
    role = str(body.get("role") or "all")[:12]
    page = str(body.get("page") or "")[:200]
    project = re.sub(r"[^A-Z0-9]", "", str(body.get("project") or "").upper())[:12]
    ctx = str(body.get("context") or "")[:MAX_CONTEXT]
    if not _BUSY.acquire(blocking=False):
        return 429, {"error": "Apollo กำลังตอบคำถามอื่นอยู่ ลองใหม่อีกสักครู่"}
    t0 = time.time()
    ok, text = True, ""
    try:
        text = (apollo or _apollo)(compose_task(q, role, page, ctx, project))
        ok = not text.startswith("❌")
    except Exception as e:                                     # noqa: BLE001 — a question never kills the service
        ok, text = False, f"Apollo ตอบไม่ได้: {str(e)[:300]}"
    finally:
        _BUSY.release()
    ms = int((time.time() - t0) * 1000)
    _log({"at": datetime.now().isoformat(timespec="seconds"), "role": role, "page": page, "project": project,
          "question": q, "ok": ok, "ms": ms, "answer_chars": len(text)})
    return 200, {"answer": text, "ok": ok, "ms": ms}


class Handler(BaseHTTPRequestHandler):
    server_version = "olympus-ask"

    def _cors(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        return origin is None or origin in ORIGINS

    def _send(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):                                        # noqa: N802
        origin = self.headers.get("Origin")
        self.send_response(204 if origin is None or origin in ORIGINS else 403)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "POST, GET")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):                                            # noqa: N802
        if self.path.split("?")[0] == "/health":
            return self._send(200, {"ok": True, "busy": _BUSY.locked(), "service": "ask-apollo"})
        self._send(404, {"error": "not found"})

    def do_POST(self):                                           # noqa: N802
        if self.path.split("?")[0] != "/ask":
            return self._send(404, {"error": "not found"})
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ORIGINS:
            return self._send(403, {"error": "ถามได้จากหน้าของ Olympus บนเครื่องนี้เท่านั้น"})
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._send(415, {"error": "JSON only"})
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"error": "bad JSON"})
        status, payload = answer(body if isinstance(body, dict) else {})
        self._send(status, payload)

    def log_message(self, fmt, *args):                           # one line per request on stderr
        sys.stderr.write("ask %s - %s\n" % (self.address_string(), fmt % args))


def serve(port: int = PORT) -> None:
    from core.utils import force_utf8_output
    force_utf8_output()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"🏛️ Ask Apollo on http://127.0.0.1:{port}/ask (origins: {', '.join(sorted(ORIGINS))})")
    httpd.serve_forever()


if __name__ == "__main__":
    serve()
