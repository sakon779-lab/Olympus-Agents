"""tools/trace_card (OLY-64): one card, Jira → contract → test design → script → result, on one page.

No network, no store: every source is a stub. Checks the matrix verdicts (covered / failing / gap /
unit / inherited), the summary numbers, that outsider-written text is escaped, and that the page
is self-contained (nothing fetched).
"""
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import trace_card as tc  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ✅ " if cond else "  ❌ ") + msg)
    if not cond:
        FAILS.append(msg)


CONTRACT = {
    "endpoints": [{"method": "POST", "path": "/passes/{id}/cancel"}],
    "worked_examples": [{"input": {"id": 7}, "expected": {"status": "CANCELLED"}}],
    "error_contract": [{"condition": "plate does not match", "status": 404, "body": {"detail": "pass not found"}},
                       {"condition": "already cancelled", "status": 409, "body": {"detail": "pass already cancelled"}},
                       {"condition": "database raises", "status": 500, "body": {"detail": "internal error"}}],
    "business_rules": ["a cancelled pass keeps its row", "the reason is stored trimmed"],
    "test_layers": {"E3": "unit"},
}

ROWS = [
    {"CaseID": "TC-001", "TestType": "Positive", "Description": "cancel <b>works</b>", "Steps": "Call POST",
     "ExpectedResult": "HTTP 200", "Covers": "B1, W1"},
    {"CaseID": "TC-002", "TestType": "Negative", "Description": "plate mismatch", "Covers": "E1"},
    {"CaseID": "TC-003", "TestType": "Negative", "Description": "twice", "Covers": "[E2]"},
]
CASES = {"TC-001": {"status": "PASS", "at": "2026-12-30T05:11:35", "script": "tests/svc/X-1.spec.ts", "line": 12,
                    "test": "TC-001 cancel works", "runs": {"PASS": 9, "FAIL": 1}, "run_id": "r1", "source": "olympus"},
         "TC-002": {"status": "FAIL", "at": "2026-12-30T05:11:35", "script": "tests/svc/X-1.spec.ts", "line": 30,
                    "test": "TC-002", "runs": {"FAIL": 1}, "run_id": "r1", "source": "olympus"}}


def stub(**over):
    base = {
        "jira": lambda k: {"success": True, "summary": "Cancel <script>alert(1)</script> a pass", "status": "Done",
                           "issue_type": "Story", "description": "Wanted: <img src=x onerror=alert(1)>"},
        "kb_ticket": lambda k: {},
        "contract": lambda k: dict(CONTRACT),
        "csv": lambda k: [dict(r) for r in ROWS],
        "cases": lambda k: CASES,
        "prs": lambda k: [{"side": "app", "repo": "o/app", "number": 90, "title": "X-1: cancel", "state": "MERGED",
                           "merged": "2026-11-19", "url": "https://github.com/o/app/pull/90", "labels": ["ai-merged"]}],
        "security": lambda k: {"findings": [], "rounds": [{"ts": "t", "kind": "card", "outcome": "finished", "probes": 67}]},
        "links": lambda: {"jira": "https://jira.example", "qa": "o/qa"},
        "tokens": lambda k: [
            {"agent": "Prometheus", "model": "unpriced-model", "calls": 41, "input": 1820343, "cached": 1765760,
             "output": 104488, "first": "2026-11-19T04:28:53+00:00", "last": "2026-11-19T04:40:02+00:00"},
            {"agent": "Hephaestus", "model": "m-flash", "calls": 43, "input": 1978893, "cached": 1934976,
             "output": 17434, "first": "2026-11-19T04:41:39+00:00", "last": "2026-11-19T04:47:06+00:00"}],
        "rates": lambda: {"m-flash": {"in": 0.14, "cached_in": 0.0028, "out": 0.28}},
        "shots": lambda k: {"TC-001": "data:image/png;base64,iVBORw0KGgo="},
        "evidence": lambda k, rows: {"ran_at": "2026-12-31T13:31:00+07:00", "commit": "544f194", "cases": {
            "TC-001": {"status": "PASS", "duration_ms": 494, "calls": [
                {"method": "POST", "path": "/passes/7/cancel", "status": 200,
                 "req": '{"plate": "<b>x</b>"}', "resp": '{"status": "CANCELLED"}'}]}}},
    }
    base.update(over)
    return base


def main():
    print("1. the matrix says what each obligation is proven by")
    d = tc.collect("x-1", sources=stub())
    v = {m["id"]: m for m in d["matrix"]}
    check(d["key"] == "X-1", "the key is normalised")
    check(v["B1"]["verdict"] == "covered" and v["B1"]["cases"] == ["TC-001"], "B1 covered by TC-001 (passing)")
    check(v["E1"]["verdict"] == "failing", "E1's only row is red → failing")
    check(v["E2"]["verdict"] == "covered" and v["E2"]["cases"] == ["TC-003"], "a bracketed Covers cell is read")
    check(v["E3"]["verdict"] == "unit", "a unit-layer error is the developer's (unit), not a gap")
    check(v["B2"]["verdict"] == "gap", "an acceptance rule no row cites is a GAP")
    check(v["W1"]["verdict"] == "covered", "a worked example a row cites is covered")

    print("2. the summary numbers")
    s = tc.summary(d)
    check(s["rows"] == 3 and s["pass"] == 1 and s["fail"] == 1 and s["not_run"] == 1, f"pass/fail/not run ({s})")
    check(s["gaps"] == ["B2"] and s["scripted"] == 2, "gaps and scripted rows counted")
    check(s["acceptance_covered"] == s["acceptance"] - 1, "acceptance coverage leaves the gap out")

    print("3. the page")
    page = tc.render(d)
    check("<script>alert(1)</script>" not in page and "&lt;script&gt;" in page, "the card's summary is escaped")
    check("<img src=x" not in page and "<b>works</b>" not in page, "card text and row text are escaped")
    check(not re.search(r"<script\b", page, re.I), "the page carries no script")
    check(not re.search(r"""(src|href)=["']https?://[^"']+\.(css|js|woff2?)""", page) and "@import" not in page
          and "fonts.googleapis" not in page, "nothing fetched: self-contained")
    check('href="https://jira.example/browse/X-1"' in page, "the card links to Jira")
    check('https://github.com/o/qa/blob/main/tests/svc/X-1.spec.ts#L12' in page, "a row links to its script line")
    check('id="TC-001"' in page and 'href="#TC-001"' in page, "matrix chips jump to their case")
    check("67 probes" in page, "the red team's work is shown")
    check("ยังไม่มีเทส: B2" in page, "the gap is named at the top")

    check(tc._local("2026-12-30T05:11:35.110000+00:00") == __import__("datetime").datetime(2026, 12, 30, 5, 11, 35,
          tzinfo=__import__("datetime").timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M"), "UTC times are shown in local time")
    print("4. holes are said, never invented")
    d2 = tc.collect("X-2", sources=stub(jira=lambda k: {}, kb_ticket=lambda k: {"summary": "from kb", "status": "To Do"},
                                        contract=lambda k: None, csv=lambda k: [], cases=lambda k: {},
                                        prs=lambda k: [], security=lambda k: None))
    p2 = tc.render(d2)
    check(d2["card"]["from"] == "kb" and "from kb" in p2, "no Jira → the KB's copy, and the page says where from")
    check("ไม่มี design contract" in p2 and "ยังไม่มี test design" in p2, "no contract / no CSV is said")

    print("6. cost per agent, screenshots, and what a live run sent and got back")
    d6 = tc.collect("X-1", sources=stub(), evidence=True)
    co = d6["cost"]
    heph = next(r for r in co["rows"] if r["agent"] == "Hephaestus")
    want = (1978893 - 1934976) / 1e6 * 0.14 + 1934976 / 1e6 * 0.0028 + 17434 / 1e6 * 0.28
    check(abs(heph["usd"] - want) < 1e-9, "a priced row = fresh input + cached input + output at the configured rate")
    check(co["usd"] == heph["usd"] and co["unpriced"] == ["unpriced-model"],
          "a model with no rate is not guessed: left out of USD and named")
    check(co["span_s"] == 18 * 60 + 13, "the time the agents worked = first call to last call")
    p6 = tc.render(d6)
    check("ค่าใช้จ่ายของการ์ดนี้" in p6 and "ไม่มีอัตรา" in p6 and "unpriced-model" in p6, "the cost table names the unpriced model")
    check("หน้าจอที่ส่งมอบ" in p6 and p6.count("data:image/png;base64,iVBORw0KGgo=") == 2,
          "a screenshot shows in the gallery and in its test case")
    check("POST /passes/7/cancel" in p6 and "&lt;b&gt;x&lt;/b&gt;" in p6 and "<b>x</b>" not in p6,
          "a live call is shown with its bodies, escaped")
    check("ผ่าน 1/1" in p6, "the live run's verdict is at the top of the test cases")
    p_off = tc.render(tc.collect("X-1", sources=stub()))
    check("ยิงจริง" not in p_off, "no --evidence = nothing is run, nothing claimed")

    try:
        import io as _io
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (1280, 900), (245, 246, 245))
        ImageDraw.Draw(im).rectangle((40, 30, 400, 260), fill=(20, 90, 80))
        buf = _io.BytesIO()
        im.save(buf, "PNG")
        small = Image.open(_io.BytesIO(tc._trim(buf.getvalue())))
        check(small.width < 450 and small.height < 300, "a page shot is cut to what the screen shows")
        check(tc._trim(b"not a png") == b"not a png", "a picture that cannot be read is kept as it was")
    except ImportError:
        print("  (Pillow missing — trim not checked)")

    print("7. a real Playwright trace is read: method, path, status, bodies; MockServer control calls left out")
    import zipfile
    zp = os.path.join(tempfile.mkdtemp(), "trace.zip")
    net = [{"type": "resource-snapshot", "snapshot": {
               "request": {"method": "POST", "url": "http://localhost:8006/passes/9/cancel",
                           "postData": {"text": "", "_file": "resources/a.json"}},
               "response": {"status": 409, "content": {"_file": "resources/b.json"}}}},
           {"type": "resource-snapshot", "snapshot": {
               "request": {"method": "GET", "url": "http://localhost:8006/passes/9"},
               "response": {"status": 200, "content": {"_sha1": "c.json"}}}},
           {"type": "resource-snapshot", "snapshot": {
               "request": {"method": "PUT", "url": "http://localhost:1087/mockserver/expectation", "postData": {"text": "{}"}},
               "response": {"status": 201, "content": {}}}}]
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("0-trace.network", "\n".join(json.dumps(x) for x in net))
        z.writestr("resources/a.json", '{"plate":"กข 1234"}')
        z.writestr("resources/b.json", '{"detail":"pass already cancelled"}')
        z.writestr("resources/c.json", '{"status":"CANCELLED"}')
    calls = tc.trace_calls(zp)
    check(len(calls) == 2 and calls[0]["method"] == "POST" and calls[0]["path"] == "/passes/9/cancel"
          and calls[0]["status"] == 409, "the app call is read and the mock's control call is not")
    check("กข 1234" in calls[0]["req"] and "already cancelled" in calls[0]["resp"], "request and response bodies are read")
    check("CANCELLED" in calls[1]["resp"], "a response stored the older way (_sha1) is read too")

    print("5. the CLI writes one file")
    out = os.path.join(tempfile.mkdtemp(), "x.html")
    orig = dict(tc.SOURCES)
    tc.SOURCES.update(stub())
    try:
        rc = tc.main(["X-1", "--out", out])
    finally:
        tc.SOURCES.clear()
        tc.SOURCES.update(orig)
    check(rc == 0 and os.path.getsize(out) > 2000, "exit 0 and the page is written")

    print(f"\n{'❌ ' + str(len(FAILS)) + ' FAILED' if FAILS else '✅ all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
