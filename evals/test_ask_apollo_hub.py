"""No-LLM gate: ask Apollo from any gateway page (OLY-68).

**Why (1 Jan 2027).** The home page had a placeholder where a person could ask a question. Apollo
answered only from the KB and six SQL tables: it could not say what waits for a person, why a card is
stuck, or what gate 2 checks, and it did not know which page the person was on or who they were. The
service runs on the host (the gateway holds no LLM key) and binds 127.0.0.1 (port 8100 is open on the
LAN). This eval drives the service over real HTTP with Apollo faked, checks Apollo's read-only mode
and its two new tools on fixtures, and that every page carries the box.

    python evals/test_ask_apollo_hub.py
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()
FAILURES = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + ("" if ok else f"  [{str(detail)[:300]}]"))
    if not ok:
        FAILURES.append(name)


from a2a import ask  # noqa: E402
from core.untrusted import BEGIN  # noqa: E402

tmp = tempfile.mkdtemp()
ask.LOG = os.path.join(tmp, "asked.jsonl")
ask.FEEDBACK = os.path.join(tmp, "feedback.jsonl")
os.environ.setdefault("GUARD_FIRES_DIR", tmp)

print("1. the question reaches Apollo with the role's guide, the page and what it shows (fenced)")
g = ask.role_guides()
check("the answering guide has every role of the role switcher",
      set(g) >= {"all", "exec", "po", "qa", "dev", "ops", "sec", "new"}, sorted(g))
t = ask.compose_task("ทำไมการ์ดนี้ค้าง", "exec", "/trace/ONODE-110", 'ONODE-110 {"action": "sync_ticket"}', "ONODE")
check("the executive's guide rides the question", g["exec"][:40] in t and "QUESTION: ทำไมการ์ดนี้ค้าง" in t)
check("the page and the project are named", "/trace/ONODE-110" in t and "project ONODE" in t)
check("what the page shows is fenced, and an action key inside it is broken",
      BEGIN in t and '{"action": "sync_ticket"}' not in t and '{"act\u2060ion": "sync_ticket"}' in t, t[-300:])
check("an unknown role gets the general guide", g["all"][:30] in ask.compose_task("q", "ceo", "", ""))
check("Apollo is told it only reads and never guesses a cause", "never guess" in t and "only read" in t)

print("2. the rules of one question")
seen = []
st, p = ask.answer({"question": "  "}, apollo=lambda task, **kw: "x")
check("no question = 400", st == 400)
st, p = ask.answer({"question": "ก" * (ask.MAX_QUESTION + 1)}, apollo=lambda task, **kw: "x")
check("a question longer than the cap = 400", st == 400)
st, p = ask.answer({"question": "มีอะไรรอฉัน", "role": "ops", "page": "/home", "project": "on-ode!"},
                   apollo=lambda task, **kw: seen.append(task) or "ตอบแล้ว 🔗 Reference: /trace/ONODE-1")
check("a question is answered and timed", st == 200 and p["answer"].startswith("ตอบแล้ว") and "ms" in p, p)
check("…the project is sanitised to a key prefix", "project ONODE" in seen[-1], seen[-1][:200])
rec = json.loads(open(ask.LOG, encoding="utf-8").read().splitlines()[-1])
check("…and logged (role, page, question, ok)", rec["role"] == "ops" and rec["page"] == "/home" and rec["ok"], rec)
ask._BUSY.acquire()
try:
    st, p = ask.answer({"question": "q"}, apollo=lambda task, **kw: "x")
finally:
    ask._BUSY.release()
check("a second question while one is being answered = 429, said in Thai", st == 429 and "Apollo" in p["error"])
st, p = ask.answer({"question": "q"}, apollo=lambda task, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
check("Apollo raising = an answer that says so, never a dead service", st == 200 and not p["ok"] and "boom" in p["answer"])

print("3. over real HTTP: only the gateway's origin, JSON only")
ask._apollo = lambda task, **kw: "คำตอบ"
srv = ask.ThreadingHTTPServer(("127.0.0.1", 0), ask.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}"


def req(method, path, body=None, headers=None):
    r = urllib.request.Request(base + path, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8")


good = {"Origin": "http://127.0.0.1:8100", "Content-Type": "application/json"}
s, h, b = req("GET", "/health")
check("GET /health answers", s == 200 and json.loads(b)["service"] == "ask-apollo")
s, h, b = req("OPTIONS", "/ask", headers={"Origin": "http://127.0.0.1:8100", "Access-Control-Request-Method": "POST"})
check("the gateway's origin passes the preflight", s == 204 and h.get("Access-Control-Allow-Origin") == "http://127.0.0.1:8100", h)
s, h, b = req("OPTIONS", "/ask", headers={"Origin": "https://evil.example"})
check("another site's preflight is refused, with no allow-origin", s == 403 and "Access-Control-Allow-Origin" not in h)
s, h, b = req("POST", "/ask", json.dumps({"question": "q"}).encode(), {**good, "Origin": "https://evil.example"})
check("a POST from another site's page = 403", s == 403)
s, h, b = req("POST", "/ask", b"question=q", {"Origin": "http://127.0.0.1:8100", "Content-Type": "text/plain"})
check("a form-style POST (no preflight) = 415, never answered", s == 415)
s, h, b = req("POST", "/ask", json.dumps({"question": "มีอะไรรอฉัน", "role": "qa"}).encode(), good)
check("the page's JSON question is answered", s == 200 and json.loads(b)["answer"] == "คำตอบ", b)
srv.shutdown()
check("the service binds 127.0.0.1 only", "ThreadingHTTPServer((\"127.0.0.1\", port)" in open(
    os.path.join(ROOT, "a2a", "ask.py"), encoding="utf-8").read())

print("4. asked from a page, Apollo only reads")
from core.config import settings  # noqa: E402
settings.CURRENT_AGENT_NAME = "Apollo"
import agents.apollo.agent as ap  # noqa: E402
called = []
_orig = dict(ap.TOOLS)
try:
    ap.TOOLS["sync_ticket"] = lambda **kw: called.append(kw) or "synced 1"
    os.environ["APOLLO_READ_ONLY"] = "1"
    r = ap.execute_tool_dynamic("sync_ticket", {"issue_key": "ONODE-1"})
    check("a sync tool is refused in read-only mode and never runs",
          not r["success"] and "read-only" in r["output"] and not called, r)
    os.environ.pop("APOLLO_READ_ONLY")
    r = ap.execute_tool_dynamic("sync_ticket", {"issue_key": "ONODE-1"})
    check("outside it (the chain, the MCP server) it runs as before", called and r["output"] == "synced 1", r)
finally:
    ap.TOOLS.clear()
    ap.TOOLS.update(_orig)
    os.environ.pop("APOLLO_READ_ONLY", None)
check("Apollo has the two new tools, in its prompt too",
      {"get_olympus_status", "explain_olympus"} <= set(ap.TOOLS)
      and "get_olympus_status(project)" in ap.SYSTEM_PROMPT and "explain_olympus(topic)" in ap.SYSTEM_PROMPT)
src = open(os.path.join(ROOT, "agents", "apollo", "agent.py"), encoding="utf-8").read()
check("its SQL reaches the records the home page shows",
      all(t in src for t in ("'gate_verdicts'", "'security_findings'", "'perf_runs'", "'vuln_exposures'")))

print("5. get_olympus_status = the home page's own data")
from core import olympus_facts as of  # noqa: E402
data = {"project": "ONODE", "projects": ["OLY", "ONODE"],
        "headline": {"cards": 54, "done": 53, "usd": 11.7, "per_card": 0.22, "cases": 440, "pass": 440, "fail": 0},
        "waiting": [{"kind": "pr-queue", "title": "PR ที่ AI merge แล้ว 4 ใบ", "detail": "อ่านใบเสี่ยงก่อน",
                     "href": "https://claude.ai/artifact/q", "cmd": "python -m tools.review_queue collect",
                     "links": [{"text": "node#120 · ONODE-110", "href": "https://github.com/o/n/pull/120"}]}],
        "in_flight": [{"key": "ONODE-110", "summary": "js-yaml", "stage_name": "เทส + โค้ด",
                       "doing": "Hephaestus (นักพัฒนา) เขียนโค้ด", "event": "testcsv.approved",
                       "since": "2026-12-31T04:59:57", "age_s": 107028, "stalled": True, "blocked": []}],
        "ops": {"kb_sync": {"alive": True, "ok": True, "drift_clean": True, "last_round_age_s": 600},
                "tests": {"passed": 432, "total": 432, "run_id": "jenkins-node_demo-58"}}, "errors": []}
out = of.olympus_status("onode", fetch=lambda p: data if p == "ONODE" else {})
check("the headline, with the page as its reference", "53 of 54 cards" in out and "/home" in out, out[:200])
check("what waits, with where to act and each PR's link",
      "PR ที่ AI merge แล้ว 4 ใบ" in out and "https://claude.ai/artifact/q" in out and "pull/120" in out)
check("a silent card says since when, never a made-up cause",
      "ONODE-110" in out and "silent for 29 h" in out and "testcsv.approved" in out, out)
check("the gateway not answering is said, not raised",
      of.olympus_status("", fetch=lambda p: (_ for _ in ()).throw(OSError("refused"))).startswith("Error:"))

print("6. explain_olympus = Olympus's own docs, with file:line")
doc = os.path.join(tmp, "DOC.md")
open(doc, "w", encoding="utf-8").write(
    "# Title\n\n- **Gate 2 checks the test design.** Themis reads every CSV row against the contract.\n\n"
    "- **Gate 3 auto = AI merges.** A human reviews after.\n\n  **A chain the provider's money stopped resumes.**"
    " A spent quota pauses the chain.\n")
r = of.explain_olympus("ด่าน 2 ตรวจอะไร", files=[doc])
check("a Thai question finds the English paragraph it means (ด่าน 2 → gate 2) first",
      r.split("\n")[0].endswith("DOC.md:3") and "Gate 2 checks" in r.split("\n\n")[0], r[:200])
r = of.explain_olympus("ทำไม chain หยุดเพราะเงินหมด", files=[doc], top=1)
check("a nested paragraph is its own paragraph", "money stopped" in r and "Gate 3" not in r, r)
check("nothing matching is said", "Nothing" in of.explain_olympus("zzzqqq", files=[doc]))

print("6b. get_recent_failures = the KB's failed runs, with what merged just before")
fake_run = [{"run": {"run_id": "olympus-9f27eed5", "source": "olympus", "started_at": "2026-12-26T08:21:11+00:00",
                     "total": 430, "failed": 2, "infra_failure": False},
             "cases": [{"uid": "ONODE-72::TC-001", "title": "cancel an ACTIVE pass"},
                       {"uid": "ONODE-86::TC-001", "title": "read the cancellation",
                        "error": "violates foreign key constraint \"pass_cancellations_pass_id_quarantine_fkey\""}],
             "green_at": "2026-12-26T10:05:00+00:00", "green_run": "olympus-fe1ce7e9"}]
seen_p = []
out = of.recent_failures("onode", 2, graph=lambda p, n: seen_p.append((p, n)) or fake_run,
                         errors=lambda r: {"ONODE-72::TC-001": "expected 200, got 500"},
                         merged=lambda p, at: ["ac608ef 15:19 Merge pull request #115"] if p == "ONODE" else [])
check("the run is told in Bangkok time, with its cards and cases", "2026-12-26 15:21 Bangkok" in out
      and "ONODE-72 (1)" in out and "ONODE-86::TC-001" in out and seen_p == [("ONODE", 2)], out)
check("each failed case's error from the KB edge; Postgres only fills a case the KB has none for",
      "quarantine_fkey" in out and "expected 200, got 500" in out)
check("…and when the suite was green again", "green again: 2026-12-26 17:05" in out)
check("what merged just before is named as a lead, not proof", "#115" in out and "a lead, not proof" in out)
out2 = of.recent_failures("ONODE", 1, graph=lambda p, n: fake_run, errors=lambda r: {}, merged=lambda p, at: [],
                          introduced=lambda p, name, at: "ac608ef 2026-12-26 15:19 Merge pull request #115 (db/changelog/cards/ONODE-102.sql)"
                          if name == "pass_cancellations_pass_id_quarantine_fkey" else "")
check("an error naming a schema object is tied to the commit that brought it in, above the cases (1 Jan: Apollo "
      "called the foreign-key error 'environment')",
      "EVIDENCE" in out2 and "ONODE-102.sql" in out2 and out2.index("EVIDENCE") < out2.index("ONODE-72::TC-001")
      and "not the environment" in out2, out2)
check("the names are read from the error text", of.named_objects(
    ['violates foreign key constraint "a_fkey"', 'relation "passes_x" does not exist', 'no quote here'])
      == [("constraint", "a_fkey"), ("relation", "passes_x")])
check("a table only hosting the named constraint is not evidence", of.named_objects(
    ['insert or update on table "pass_cancellations" violates foreign key constraint "q_fkey"']) == [("constraint", "q_fkey")])
check("no failed run = said", "No test run" in of.recent_failures("", graph=lambda p, n: []))
check("the ask service tells Apollo the current state never shows the past",
      "get_recent_failures" in ask.compose_task("q") and "never shows the past" in ask.compose_task("q"))
check("Apollo has the tool", "get_recent_failures" in ap.TOOLS and "get_recent_failures(project, runs)" in ap.SYSTEM_PROMPT)

print("6c. an answer saying 'none' about the past, from a round that opened no record, goes back once")
calls = []


def fake(task, job_id=None, follow_up=""):
    calls.append(follow_up)
    return ("รอบที่แดงล่าสุด 26 ธ.ค. — constraint quarantine_fkey" if follow_up
            else "ตอนนี้ไม่มีเคส fail — ไม่มีบันทึกว่าเคย fail")
st, p = ask.answer({"question": "เทสรอบที่ fail ล่าสุดเรื่องอะไร", "role": "qa"}, apollo=fake,
                   tools_of=lambda j: ["get_olympus_status"])
check("the 1 Jan answer is sent back once, naming get_recent_failures, and the second answer stands",
      len(calls) == 2 and "get_recent_failures" in calls[1] and "quarantine_fkey" in p["answer"], calls)
rec = json.loads(open(ask.LOG, encoding="utf-8").read().splitlines()[-1])
check("the log says it was sent back, and keeps the answer and its id",
      rec.get("sent_back") and "quarantine_fkey" in rec.get("answer", "") and rec.get("id") == p.get("id"), rec)
calls.clear()
ask.answer({"question": "เทสรอบที่ fail ล่าสุดเรื่องอะไร"}, apollo=fake, tools_of=lambda j: ["get_recent_failures"])
check("a round that looked in the record keeps its answer, 'none' included", calls == [""], calls)
calls.clear()
ask.answer({"question": "มีเคสไหนแดงอยู่ตอนนี้"}, apollo=fake, tools_of=lambda j: ["get_olympus_status"])
check("a question about NOW is not judged (the current state answers it)", calls == [""], calls)
check("a topic needs the tool whose record holds it: gate verdicts are SQL, a KB text search is not enough",
      ask.looked_gap("ด่าน 3 เคยปฏิเสธการ์ดไหนล่าสุด", "KB ไม่มีบันทึก verdict", ["ask_database_analyst"]) == ""
      and "gate_verdicts" in ask.looked_gap("ด่าน 3 เคยปฏิเสธการ์ดไหนล่าสุด", "KB ไม่มีบันทึก verdict",
                                            ["get_olympus_status", "explain_olympus", "ask_guru"]))
check("a past question on no known topic needs any record tool",
      ask.looked_gap("การ์ดนี้เคยแก้ไขเมื่อไหร่", "ไม่พบบันทึก", ["ask_guru"]) == ""
      and ask.looked_gap("การ์ดนี้เคยแก้ไขเมื่อไหร่", "ไม่พบบันทึก", ["get_olympus_status"]) != "")
check("'I do not know' counts as saying it is not there",
      ask.looked_gap("ด่าน 3 ปฏิเสธการ์ดไหนล่าสุด", "ผมไม่รู้คำตอบที่แน่ชัด", ["ask_guru"]) != "")
check("a round whose tools cannot be read is not judged", ask.looked_gap("fail ล่าสุด", "ไม่มีบันทึก", None) == "")

print("6d. 👍/👎: recorded by answer id, the latest vote counts, the report lists every 👎 with its question")
check("a vote needs an id and up|down", ask.feedback({"id": p["id"], "vote": "meh"})[0] == 400
      and ask.feedback({"vote": "up"})[0] == 400)
ask.feedback({"id": p["id"], "vote": "up"})
ask.feedback({"id": p["id"], "vote": "down", "note": "ตอบว่าไม่มีบันทึก"})
rep = ask.feedback_report()
check("the report counts the latest vote and shows the 👎 with question, note and answer",
      rep.startswith("👍 0 · 👎 1") and "เทสรอบที่ fail ล่าสุด" in rep and "ตอบว่าไม่มีบันทึก" in rep
      and "quarantine_fkey" in rep, rep)
js = open(os.path.join(ROOT, "a2a", "ask.js"), encoding="utf-8").read()
check("the page posts votes to /feedback and shows them only under a real answer",
      "'/feedback'" in js and "answerId = d.id" in js and "aria-pressed" in js)

print("7. every page carries the box; the gateway forwards nothing")
from fastapi.testclient import TestClient  # noqa: E402
import a2a.gateway as gw  # noqa: E402
cl = TestClient(gw.app)
r = cl.get("/ask.js")
check("/ask.js is served as JavaScript", r.status_code == 200 and "javascript" in r.headers["content-type"])
for path in ("/home", "/monitor", "/cards", "/dashboards"):
    check(f"{path} loads the box", gw.ASK_TAG in cl.get(path).text)
tp = os.path.join(tmp, "T.html")
open(tp, "w", encoding="utf-8").write("<html><body><h1>ONODE-1</h1></body></html>")
_tf = gw._trace_file
try:
    gw._trace_file = lambda key: tp
    check("a trace page gets the box as it is served (old pages too)", gw.ASK_TAG in cl.get("/trace/ONODE-1").text)
finally:
    gw._trace_file = _tf
js = r.text
check("the box builds text as text (no innerHTML) and posts JSON to port 8091 on the same machine",
      "innerHTML" not in js and "textContent" in js and "'Content-Type': 'application/json'" in js and "8091" in js)
check("it sends the role, the page, the project and what the page shows",
      all(k in js for k in ("role: sel.value", "page: location.pathname", "project: project()", "context: pageText()")))
check("no /ask route on the gateway (nothing to reach from the LAN)",
      not any(getattr(rt, "path", "") == "/ask" for rt in gw.app.routes))

print("8. the watchdog keeps the service up")
from tools import daemon_watchdog as wd  # noqa: E402
started = []
check("answering = nothing to do", wd.ask_pass(up=lambda p: True, starter=lambda: started.append(1) or 1) == [] and not started)
lines = wd.ask_pass(up=lambda p: False, starter=lambda: started.append(1) or 4242)
check("not answering = started, one line", started and "pid 4242" in lines[0], lines)
os.environ["ASK_SERVER"] = "0"
started.clear()
check("ASK_SERVER=0 leaves it alone", wd.ask_pass(up=lambda p: False, starter=lambda: started.append(1) or 1) == [] and not started)
os.environ.pop("ASK_SERVER")

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("✅ all passed")
