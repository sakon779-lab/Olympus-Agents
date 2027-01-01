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

An answer to a question about the PAST that says a thing does not exist, from a round that never opened
the tool keeping that record, is sent back once (`completion.looked_before_absent`). A 👍/👎 under each
answer goes to logs/ask/feedback.jsonl; `python -m a2a.ask --feedback` lists the 👎 with their question.
"""
import json
import os
import re
import sys
import threading
import time
import uuid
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
FEEDBACK = os.path.join(ROOT, "logs", "ask", "feedback.jsonl")
_BUSY = threading.Lock()

# ---------------------------------------------------------------- looked before saying "none"
# 1 Jan 2027: asked "what was the last failing run about", Apollo read only the current (green) state and
# answered that no failure was on record. A prompt line asking it to look first is advice; this is the check.
# Tools that read a RECORD (the KB, Postgres, the test history). get_olympus_status is NOW; explain_olympus
# is the docs; the sync tools are refused here.
RECORD_TOOLS = frozenset({"ask_guru", "ask_database_analyst", "ask_tech_lead", "search_test_cases_by_vector",
                          "get_ticket_automation_coverage", "trace_code_impact", "get_test_results",
                          "get_recent_failures"})
_PAST = re.compile(r"ล่าสุด|เคย|ครั้งก่อน|รอบก่อน|ที่แล้ว|ย้อนหลัง|ประวัติ|เมื่อไ[รห]|\blast\b|\bever\b|previous|"
                   r"history|\bago\b|\bwhen\b|yesterday|เมื่อวาน", re.I)
# a topic -> the tool whose record holds it. Searching the KB's text (ask_guru) is a record tool, but it
# does not hold these: the same day Apollo answered "gate 3 ever rejected?" from ask_guru and said the KB
# keeps no such list, while gate_verdicts held ONODE-96's rejection of 24 Dec.
TOPICS = [
    (re.compile(r"fail|แดง|พัง|ล้ม|ไม่ผ่าน|\bred\b|broke|regress", re.I), "get_recent_failures",
     "get_recent_failures — the KB keeps every test run and the error of every failed case"),
    (re.compile(r"ด่าน|gate|verdict|ปฏิเสธ|reject|approve|อนุมัติ", re.I), "ask_database_analyst",
     "ask_database_analyst on table gate_verdicts (every gate's verdict: issue_key, gate, engine, verdict, "
     "reasons, decided_at)"),
    (re.compile(r"finding|ช่องโหว่|โจมตี|red team|security|vulnerab|advisory|cve", re.I), "ask_database_analyst",
     "ask_database_analyst on security_findings / vuln_exposures / vuln_rounds / vuln_proofs"),
    (re.compile(r"perf|k6|p95|ช้า|latency|throughput|capacity|โหลด", re.I), "ask_database_analyst",
     "ask_database_analyst on perf_runs"),
]
_ABSENT = re.compile(r"ไม่มี(?:บันทึก|ข้อมูล|ประวัติ|รอบ|เคส|การ)|ไม่พบ|ไม่เจอ|ยังไม่เคย|ไม่เคย|ไม่ได้เก็บ|บอกไม่ได้|"
                     r"ไม่รู้|ไม่ทราบ|ยืนยัน(?:ได้)?ไม่ได้|ไม่(?:ได้|สามารถ)ยืนยัน|ไม่แน่ใจ|"
                     r"(?:do not|don't) know|not sure|unknown|"
                     r"no (?:record|data|history|failure)|not on record|nothing (?:on record|recorded)|"
                     r"never (?:failed|been|ran|run|recorded)|(?:can ?not|cannot|couldn't|could not) (?:find|tell)", re.I)


def looked_gap(question: str, answer: str, tools) -> str:
    """'' when the answer may stand, else the tool(s) it should have looked with. Judged only for a
    question about the past whose answer says something is not there; `tools` None = not known (no
    checkpoint) — nothing is claimed about a round that cannot be read."""
    if tools is None or not _PAST.search(question or "") or not _ABSENT.search(answer or ""):
        return ""
    used = set(tools)
    for topic, tool, hint in TOPICS:
        if topic.search(question):
            return "" if tool in used else hint
    if used & RECORD_TOOLS:
        return ""
    return ("ask_database_analyst (gate verdicts, findings, perf runs, vulnerabilities, test runs) or "
            "ask_guru (cards, contracts, code, test cases)")


def _tools_of(job_id: str):
    """The actions Apollo took in this job, read from its checkpoint; None when it cannot be read."""
    try:
        from agents.apollo.agent import checkpoint_state
        from core.parser import extract_all_jsons
        hist = (checkpoint_state(job_id) or {}).get("history")
        if not hist:
            return None
        out = []
        for m in hist:
            if m.get("role") == "assistant":
                out += [str(a.get("action")) for a in extract_all_jsons(str(m.get("content") or ""))
                        if isinstance(a, dict) and a.get("action")]
        return out
    except Exception:  # noqa: BLE001 — unknown, not "looked nowhere"
        return None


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


def _apollo(task: str, job_id: str = None, follow_up: str = "") -> str:
    os.environ["APOLLO_READ_ONLY"] = "1"
    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Apollo"
    from agents.apollo.agent import run_apollo_task
    out = (run_apollo_task(task, max_steps=MAX_STEPS, job_id=job_id, resume=True, follow_up=follow_up)
           if follow_up else run_apollo_task(task, max_steps=MAX_STEPS, job_id=job_id))
    return str(out or "Apollo stopped before it could answer (see logs/apollo).")


def follow_up_text(gap: str) -> str:
    return (f"CHECK BEFORE THIS ANSWER STANDS: your answer says something is not there, but this round never "
            f"opened the record that would show it. The current state never shows the past. Look with {gap}, "
            f"then answer again. If it is still not there, say so and name where you looked.")


def _log(rec: dict) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def answer(body: dict, apollo: Callable[..., str] = None, tools_of: Callable = None) -> tuple:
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
    ok, text, gap, qid = True, "", "", uuid.uuid4().hex[:10]
    job = f"ask_{qid}"
    try:
        run = apollo or _apollo
        task = compose_task(q, role, page, ctx, project)
        text = run(task, job_id=job)
        gap = looked_gap(q, text, (tools_of or _tools_of)(job))
        if gap:                                                 # once: the second answer stands
            from core import guard_fires
            guard_fires.fired("completion.looked_before_absent", outcome="block", agent="Apollo")
            text = run(task, job_id=job, follow_up=follow_up_text(gap))
        ok = not text.startswith("❌")
    except Exception as e:                                     # noqa: BLE001 — a question never kills the service
        ok, text = False, f"Apollo ตอบไม่ได้: {str(e)[:300]}"
    finally:
        _BUSY.release()
    ms = int((time.time() - t0) * 1000)
    _log({"at": datetime.now().isoformat(timespec="seconds"), "id": qid, "role": role, "page": page,
          "project": project, "question": q, "ok": ok, "ms": ms, "sent_back": gap or None, "answer": text[:4000]})
    return 200, {"answer": text, "ok": ok, "ms": ms, "id": qid}


def feedback(body: dict, log: str = None) -> tuple:
    """A 👍 / 👎 on one answer, by its id; a 👎 may say what was wrong."""
    qid = re.sub(r"[^a-f0-9]", "", str(body.get("id") or ""))[:10]
    vote = str(body.get("vote") or "")
    if not qid or vote not in ("up", "down"):
        return 400, {"error": "id and vote (up|down) required"}
    rec = {"at": datetime.now().isoformat(timespec="seconds"), "id": qid, "vote": vote,
           "note": str(body.get("note") or "").strip()[:1000]}
    path = log or FEEDBACK
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return 200, {"ok": True}


def feedback_report(asked: str = None, votes: str = None) -> str:
    """Every 👎 with its question, role and answer; then the count of each vote."""
    def rows(p):
        try:
            with open(p, encoding="utf-8") as f:
                return [json.loads(x) for x in f if x.strip()]
        except (OSError, ValueError):
            return []
    by_id = {r.get("id"): r for r in rows(asked or LOG) if r.get("id")}
    latest = {}
    for v in rows(votes or FEEDBACK):
        latest[v["id"]] = v                                     # a person may change their vote
    up = sum(1 for v in latest.values() if v["vote"] == "up")
    down = [v for v in latest.values() if v["vote"] == "down"]
    out = [f"👍 {up} · 👎 {len(down)}"]
    for v in down:
        a = by_id.get(v["id"], {})
        out.append(f"\n👎 {v['at']} [{a.get('role', '?')}] {a.get('page', '')}\n  Q: {a.get('question', '(not in the log)')}"
                   + (f"\n  what was wrong: {v['note']}" if v.get("note") else "")
                   + (f"\n  sent back once: {a['sent_back']}" if a.get("sent_back") else "")
                   + f"\n  A: {' '.join(str(a.get('answer', '')).split())[:400]}")
    return "\n".join(out)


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
        route = self.path.split("?")[0]
        if route not in ("/ask", "/feedback"):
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
        body = body if isinstance(body, dict) else {}
        status, payload = answer(body) if route == "/ask" else feedback(body)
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
    if "--feedback" in sys.argv:
        from core.utils import force_utf8_output
        force_utf8_output()
        print(feedback_report())
    else:
        serve()
