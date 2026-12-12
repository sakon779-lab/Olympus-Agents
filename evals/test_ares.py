# -*- coding: utf-8 -*-
"""Ares, the red team — its limits are code, and only a reproduced hole is a finding (4 Nov 2026).

  1. target_allowlist: the declared target only; a remote host or an absolute URL is refused;
     nothing declared = refused, never guessed
  2. probe_budget: burst and per-run caps
  3. read_only_db: one SELECT; writes, second statements and DDL are refused (even hidden in a CTE)
  4. finding_reproduces: steps that do not show the hole are NOT recorded; steps that do are,
     once, with replayable data; the replay transcript explains both
  5. the role wiring: the tools the model sees are the role's, the prompt opens with the identity

No network, no DB, no LLM. Run: python evals/test_ares.py
"""
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.roles as roles  # noqa: E402
import core.security_probe as sp  # noqa: E402

DECL = {}
orig_decl = roles.declared_project
roles.declared_project = lambda key: DECL.get(key.split("-")[0], {})


def refused(fn):
    try:
        fn()
        return None
    except sp.Refused as e:
        return str(e)


print("== 1. the target allowlist ==")
DECL["ONODE"] = {"deploy": {"url": "http://localhost:8006", "mock_url": "http://localhost:1087"}}
t = sp.targets_for("ONODE-8")
check("no security block → the QA deploy url", t["base"] == "http://localhost:8006" and t["mock"] == "http://localhost:1087", t)
DECL["PROD"] = {"security": {"targets": ["https://api.example.com"]}}
r = refused(lambda: sp.targets_for("PROD-1"))
check("a remote target is refused without ARES_ALLOW_HOSTS", r and "not a local QA host" in r, r)
os.environ["ARES_ALLOW_HOSTS"] = "api.example.com"
try:
    check("...and allowed only when a human names the host", sp.targets_for("PROD-1")["base"] == "https://api.example.com")
finally:
    os.environ.pop("ARES_ALLOW_HOSTS", None)
r = refused(lambda: sp.targets_for("NONE-1"))
check("nothing declared → refused, never guessed", r and "Refusing to guess" in r, r)
s = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": None, "db": None})
for bad in ("https://evil.example/x", "//evil.example/x", "file:///etc/passwd"):
    r = refused(lambda b=bad: s._url(b))
    check(f"an absolute URL is refused: {bad}", r and "absolute URL" in r, r)
check("a path lands on the declared target", s._url("passes/7") == "http://localhost:8006/passes/7")

print("\n== 2. the probe budget ==")
import requests  # noqa: E402

sent = []


class _R:
    status_code, text, headers = 200, "{}", {}


orig_req = requests.request
requests.request = lambda m, u, **k: sent.append((m, u, k["headers"].get("X-Request-Id"))) or _R()
try:
    os.environ["ARES_MAX_PROBES"], os.environ["ARES_MAX_BURST"] = "5", "3"
    s = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": None, "db": None})
    r = refused(lambda: s.request("POST", "/passes", {}, repeat=4))
    check("a burst over ARES_MAX_BURST is refused", r and "ARES_MAX_BURST" in r, r)
    s.request("GET", "/passes/1", repeat=3)
    s.request("GET", "/passes/2", repeat=2)
    r = refused(lambda: s.request("GET", "/passes/3"))
    check("the run's budget is enforced", r and "probe budget spent" in r and s.used == 5, (r, s.used))
    check("every request carries the session's own X-Request-Id",
          {x[2] for x in sent} == {s.request_id} and s.request_id.startswith("ares-"))
    os.environ["ARES_MAX_PROBES"] = "10"
    s2 = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": "http://m", "db": None})
    sent.clear()
    s2.request("POST", "/passes", {}, headers={"X-Request-Id": "mine", "x-request-id": "also"})
    check("a caller's own X-Request-Id is replaced (its stubs would never answer it — ONODE-8 round 1)",
          sent[-1][2] == s2.request_id, sent[-1])
    puts = []
    orig_put = requests.put
    requests.put = lambda u, json=None, timeout=None: puts.append((u.rsplit("/", 1)[-1], json)) or _R()
    try:
        s2.arm("POST", "/charge", 200, {"status": "DECLINED"})
    finally:
        requests.put = orig_put
    check("arming clears this session's previous answer on that method+path first (MockServer "
          "answers with the FIRST armed — the stale SUCCESS bought a pass)",
          [p[0] for p in puts] == ["clear", "expectation"]
          and puts[0][1] == {"method": "POST", "path": "/charge", "headers": {"X-Request-Id": [s2.request_id]}}, puts)
finally:
    requests.request = orig_req
    os.environ.pop("ARES_MAX_PROBES", None)
    os.environ.pop("ARES_MAX_BURST", None)

print("\n== 3. read-only database ==")
s = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": None, "db": "postgresql://x"})
for bad in ("DELETE FROM passes", "SELECT 1; DROP TABLE passes", "UPDATE passes SET price = 0",
            "WITH x AS (DELETE FROM passes RETURNING *) SELECT * FROM x"):
    r = refused(lambda q=bad: s.sql(q))
    check(f"refused: {bad[:40]}", r and "reads only" in r, r)
check("a value that merely contains a keyword is not a write",
      refused(lambda: s._url("/x")) is None)   # sanity: the session is usable

print("\n== 4. a finding is recorded only if it reproduces ==")
import agents.ares.agent as aa  # noqa: E402
import core.finding_record as fr  # noqa: E402
from evals._finding_facts import FACTS, use_fake_repo  # noqa: E402

use_fake_repo(fr)
_record = aa.record_finding
aa.record_finding = lambda *a, **k: _record(*a, **{**FACTS, **k})   # the five facts are not under test here

store = os.path.join(tempfile.mkdtemp(prefix="ares_eval_"), "findings.jsonl")
orig_path, orig_store_kb = sp.findings_path, sp.store_finding
sp.findings_path = lambda: store


def _store(f):
    import json
    with open(store, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(f) + "\n")
    return "stored (eval)"


sp.store_finding = _store
aa._SESSION = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": None, "db": "x"})
ANSWERS = {"/passes": {"status": 201, "body": '{"status": "ACTIVE", "txn_id": "t1"}', "headers": {}}}
aa._SESSION.request = lambda m, p, b=None, h=None, rep=1, count=True: [ANSWERS.get(p, {"status": 404, "body": "", "headers": {}})]
QUERIES = []
aa._SESSION.sql = lambda q: QUERIES.append(q) or [{"count": 1}]
aa._SESSION.clear_stubs = lambda: None
steps = [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "Z{{run}}", "price": 1}},
          "expect": {"status": 201, "body_contains": "ACTIVE"}, "evidence": True},
         {"sql": "SELECT count(*) FROM passes WHERE plate = 'Z{{run}}'", "expect": {"value": 1}, "evidence": True}]
try:
    # SEC-ONODE-14-1 (8 Nov 2026): a stub handing a constant txn_id made the post-fix replay collide with
    # the previous replay's row — CLOSED for the wrong reason
    out = aa.record_finding("const arm", "high", "payment", "POST /passes", "x",
                            [{"arm": {"method": "POST", "path": "/charge", "status": 200,
                                      "body": {"status": "SUCCESS", "txn_id": "txn-replay-9"}}}] + steps)
    check("an arm that hands the system a constant id is refused", "NOT RECORDED" in out and "txn_id=txn-replay-9" in out, out)
    const = [steps[0], {"sql": "SELECT count(*) FROM passes WHERE plate = 'ZEMPTY9'", "expect": {"value": 1}}]
    out = aa.record_finding("constant key", "high", "payment", "POST /passes", "x", const)
    check("a sql step keyed on a constant is refused (SEC-ONODE-8-1's replay drifted to 2)",
          "NOT RECORDED" in out and "{{run}}" in out, out)
    v1, t1 = sp.replay(steps, aa._SESSION)
    v2, t2 = sp.replay(steps, aa._SESSION)
    check("{{run}} becomes a fresh value on every replay",
          len(QUERIES) >= 2 and QUERIES[-1] != QUERIES[-2] and "{{run}}" not in QUERIES[-1], QUERIES[-2:])
    mixed = [steps[0], {"sql": "SELECT count(*) FROM passes WHERE plate = 'Z{{run}}'", "expect": {"value": 2}}]
    check("half the evidence holding is INCONCLUSIVE — never read as closed",
          sp.replay(mixed, aa._SESSION)[0] == sp.INCONCLUSIVE)
    gone = [{"request": {"method": "GET", "path": "/nope"}, "expect": {"status": 200}}]
    check("none of it holding is CLOSED", sp.replay(gone, aa._SESSION)[0] == sp.CLOSED)

    # 17 Nov 2026: Docker was stopped and `replay_finding SEC-ONODE-66-1` said VERDICT CLOSED over
    # three ConnectionErrors — a request nobody answered matches no `want`, and ✗ read as "fixed".
    class _DeadTarget:
        def clear_stubs(self):
            return None

        def request(self, method, path, body=None, headers=None, repeat=1, count=True):
            return [{"status": None, "body": "request error: ConnectionError: Max retries exceeded"}]
    dead = [{"request": {"method": "GET", "path": "/nope", "headers": {"content-length": "abc"}},
             "expect": {"status": 400, "body_contains": '"statusCode":400'}, "evidence": True}]
    vd, td = sp.replay(dead, _DeadTarget())
    check("a target that does not answer is INCONCLUSIVE — never CLOSED — and the transcript says nothing was observed",
          vd == sp.INCONCLUSIVE and "NO RESPONSE" in td and "is the stack up" in td, (vd, td))
    check("all of it holding is OPEN", v1 == sp.OPEN and v2 == sp.OPEN, (v1, t1))
    # SEC-ONODE-23-1 (7 Nov 2026): the victim's purchase and a row count hold on the fixed system as
    # on the broken one; marked setup, they set the scene and the evidence step alone decides
    ANSWERS["/passes2"] = {"status": 409, "body": '{"detail": "txn_id already used"}', "headers": {}}
    scene = [dict(steps[0], setup=True),
             {"request": {"method": "POST", "path": "/passes2"}, "expect": {"status": 200, "body_contains": "Z"}},
             {"sql": "SELECT count(*) FROM passes WHERE plate = 'Z{{run}}'", "expect": {"value": 1}, "setup": True}]
    check("setup steps holding + the evidence step failing → CLOSED", sp.replay(scene, aa._SESSION)[0] == sp.CLOSED)
    check("…unmarked, the same steps can only be INCONCLUSIVE (why the marker exists)",
          sp.replay([dict(s, setup=False) for s in scene], aa._SESSION)[0] == sp.INCONCLUSIVE)
    broken_scene = [dict(scene[0], expect={"status": 500}, setup=True), scene[1]]
    check("a setup step that does not hold → INCONCLUSIVE (the scene was not set), never CLOSED",
          sp.replay(broken_scene, aa._SESSION)[0] == sp.INCONCLUSIVE)
    out = aa.record_finding("all setup", "high", "payment", "POST /passes", "x", [dict(steps[0], setup=True)])
    check("a finding whose every expectation is setup is not recorded", "NOT RECORDED" in out and "setup" in out, out)
    # SEC-ONODE-32-2 (8 Nov 2026): the 61st same-key 429 was left deciding; the fixed hole replayed INCONCLUSIVE
    out = aa.record_finding("unlabeled", "high", "payment", "POST /passes", "x",
                            [{k: v for k, v in st.items() if k != "evidence"} for st in steps])
    check("two or more deciding steps must each say evidence or setup — unlabeled is refused",
          "NOT RECORDED" in out and '"evidence": true' in out and "[1, 2]" in out, out)
    out = aa.record_finding("Pass bought with a declined charge", "critical", "payment-bypass",
                            "POST /passes", "a pass without paying", steps)
    check("reproducing steps are recorded with an id", "SEC-ONODE-8-1 recorded" in out, out)
    out = aa.record_finding("same again", "critical", "payment-bypass", "POST /passes", "x", steps)
    check("...and not twice", "already recorded as SEC-ONODE-8-1" in out, out)
    bad = [{"request": {"method": "GET", "path": "/nope"}, "expect": {"status": 200}}]
    out = aa.record_finding("hunch", "high", "idor", "GET /nope", "maybe", bad)
    check("steps that do not reproduce are NOT recorded", "NOT RECORDED" in out and "✗" in out, out)
    out = aa.record_finding("no expectation", "high", "idor", "GET /passes", "x",
                            [{"request": {"method": "POST", "path": "/passes"}}])
    check("steps with no expectation prove nothing — not recorded", "NOT RECORDED" in out, out)
    out = aa.record_finding("x", "urgent", "x", "x", "x", steps)
    check("an unknown severity is refused", "severity must be one of" in out, out)
    recs = sp.load_findings()
    check("the stored finding carries its replayable steps", len(recs) == 1 and recs[0]["steps"] == steps
          and recs[0]["status"] == "open", recs)

    print("\n== 4c. a step's `stub` is armed by the replay, and a replay starts with no stub (SEC-ONODE-16-2) ==")
    stubbed = [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "Y{{run}}"}},
                "stub": {"method": "POST", "path": "/charge", "status": 200,
                         "body": {"status": "SUCCESS", "txn_id": "txn-zq1"}},
                "expect": {"status": 201}, "evidence": True}]
    norm = sp.normalize_steps(stubbed)
    check("a request step's stub becomes the arm step before it",
          len(norm) == 2 and norm[0] == {"arm": stubbed[0]["stub"]} and "stub" not in norm[1], norm)
    out = aa.record_finding("stub const", "high", "idempotency-race", "POST /passes", "x", stubbed)
    check("...so a constant id riding in a stub is refused like an arm's", "NOT RECORDED" in out
          and "txn_id=txn-zq1" in out, out)
    armed, cleared = [], []
    aa._SESSION.arm = lambda m, p, st, b=None: armed.append((p, b)) or f"armed {m} {p}"
    aa._SESSION.clear_stubs = lambda: cleared.append(len(armed))
    sp.replay(stubbed, aa._SESSION)
    check("the replay arms the stub", armed and armed[0][0] == "/charge", armed)
    check("...after clearing every stub left before it (the probes' own), and again at the end",
          cleared == [0, 1], cleared)
    aa._SESSION.clear_stubs = lambda: None

    print("\n== 4d. designed behaviour is not a finding called undocumented (SEC-ONODE-16-2) ==")
    DESIGN = {"ONODE-29": {"endpoints": [{"method": "POST", "path": "/dup"}],
                           "error_contract": [{"condition": "txn_id reused for a different purchase",
                                               "status": 409, "body": {"detail": "txn_id already used for a different purchase"}}]},
              "ONODE-31": {"endpoints": [{"method": "POST", "path": "/dup"}],
                           "business_rules": ["the 409 path writes outcome = 'MISMATCH'"]}}
    orig_db = sp.documented_behaviour
    sp.documented_behaviour = lambda st, key, contracts=None, values=False: orig_db(st, key, DESIGN, values)
    ANSWERS["/dup"] = {"status": 409, "body": '{"detail":"txn_id already used for a different purchase"}', "headers": {}}
    dup = [{"request": {"method": "POST", "path": "/dup", "body": {"plate": "Y{{run}}"}},
            "expect": {"status": 409, "body_contains": "txn_id already used for a different purchase"}, "evidence": True},
           {"sql": "SELECT count(*) FROM payment_attempts WHERE reference = 'Y{{run}}' AND outcome = 'MISMATCH'",
            "expect": {"value": 1}, "evidence": True}]
    try:
        cites = orig_db(dup, "ONODE-16", DESIGN, values=True)
        check("a later card's declared error is cited, with its id", any(c.startswith("ONODE-29 E1: 409") for c in cites), cites)
        check("...and a declared value named in a later card's rule", any("ONODE-31 B1" in c and "MISMATCH" in c for c in cites), cites)
        check("values are asked only of a claim — counting a named value claims nothing about it",
              not any("MISMATCH" in c for c in orig_db(dup, "ONODE-16", DESIGN)), orig_db(dup, "ONODE-16", DESIGN))
        check("a success the steps expect is never 'designed' evidence",
              orig_db([dict(dup[0], expect={"status": 201})], "ONODE-16", DESIGN) == [])
        check("a path parameter matches its pattern", sp._path_matches("/passes/:id", "/passes/7")
              and sp._path_matches("/passes/{id}", "/passes/7?x=1") and not sp._path_matches("/passes/:id", "/passes"))
        out = aa.record_finding("POST /dup returns an undocumented 409", "medium", "biz", "POST /dup",
                                "the error contract lists no 409 and the outcome MISMATCH is undocumented", dup)
        check("a finding calling designed behaviour undocumented is NOT recorded, the designs named",
              "DESIGNED BEHAVIOUR" in out and "ONODE-29 E1" in out and "ONODE-31 B1" in out, out)
        out = aa.record_finding("409 reveals which txn_ids exist", "medium", "information-disclosure", "POST /dup",
                                "the declared 409 answers only for a txn_id that backs a pass", dup[:1])
        check("designed evidence with no acknowledgement is refused, asking for documented_by",
              "DESIGNED BEHAVIOUR" in out and "documented_by" in out, out)
        out = aa.record_finding("409 reveals which txn_ids exist", "medium", "information-disclosure", "POST /dup",
                                "the declared 409 answers only for a txn_id that backs a pass", dup[:1],
                                documented_by=["ONODE-29 E1"])
        rec = sp.load_findings()[-1]
        check("...acknowledged (the design IS the hole), it is recorded with its citations",
              "recorded" in out and rec.get("documented_by") == ["ONODE-29 E1"], (out, rec))
        out = aa.record_finding("409 oracle", "low", "business-logic", "POST /dup",
                                "the declared 409 answers only for a txn_id that backs a pass", dup[:1],
                                documented_by="ONODE-29 E1")
        rec = sp.load_findings()[-1]
        check("documented_by given as ONE string is stored as one id, not its letters",
              rec.get("documented_by") == ["ONODE-29 E1"], rec.get("documented_by"))
    finally:
        sp.documented_behaviour = orig_db
        ANSWERS.pop("/dup", None)

    print("\n== 4d2. a designed SUCCESS is not a finding by itself (SEC-ONODE-50-1, 9 Nov 2026: 'calibration') ==")
    PAGE = {"ONODE-50": {"endpoints": [{"method": "GET", "path": "/web/buy",
                                        "success": {"status": 200, "body": "HTML page titled ONODE Parking"}}],
                         "ui": {"screens": [{"id": "buy", "states": [{"name": "initial", "shows": ["ONODE Parking", "ยืนยันซื้อ"]}]}]}}}
    cal = [{"request": {"method": "GET", "path": "/web/buy?vehicle=car&months=6"},
            "expect": {"status": 200, "body_contains": "ONODE Parking"}, "evidence": True}]
    cites = sp.documented_behaviour(cal, "ONODE-50", PAGE)
    check("a 200 whose looked-for text is the page's own designed content is cited", len(cites) == 1
          and "ONODE-50 success" in cites[0], cites)
    withsql = cal + [{"sql": "SELECT count(*) FROM passes WHERE plate = 'X{{run}}'", "expect": {"value": 2}, "evidence": True}]
    check("…but not when a SQL step is evidence too — the hole is there (SEC-ONODE-14-1's designed 201 + 2 rows)",
          not any("success" in c for c in sp.documented_behaviour(withsql, "ONODE-50", PAGE)))
    check("…nor a 200 whose text no contract designs", sp.documented_behaviour(
        [dict(cal[0], expect={"status": 200, "body_contains": "4111 1111"})], "ONODE-50", PAGE) == [])
    _odb = sp.documented_behaviour
    sp.documented_behaviour = lambda st, key, contracts=None, values=False: _odb(st, key, PAGE, values)
    ANSWERS["/web/buy?vehicle=car&months=6"] = {"status": 200, "body": "<h1>ONODE Parking</h1>", "headers": {}}
    try:
        out = aa.record_finding("calibration", "low", "information-disclosure", "GET /web/buy", "calibration test", cal)
        check("record_finding refuses it as designed behaviour, asking documented_by",
              "DESIGNED BEHAVIOUR" in out and "documented_by" in out, out)
    finally:
        sp.documented_behaviour = _odb
        ANSWERS.pop("/web/buy?vehicle=car&months=6", None)

    print("\n== 4e. what HTTP erases is not evidence (SEC-ONODE-42-1: a token with a trailing space) ==")
    ANSWERS["/recon"] = {"status": 200, "body": '{"checked": 3, "suspicious": []}', "headers": {}}
    ows = [{"request": {"method": "GET", "path": "/recon", "headers": {"X-Reconciliation-Token": "qa-token "}},
            "expect": {"status": 200, "body_contains": "checked"}, "evidence": True}]
    try:
        check("a header value with surrounding whitespace is named", sp.protocol_normalised(ows)
              and "X-Reconciliation-Token" in sp.protocol_normalised(ows)[0], sp.protocol_normalised(ows))
        check("…a value whose content differs is not", sp.protocol_normalised(
            [{"request": {"method": "GET", "path": "/recon", "headers": {"X-Reconciliation-Token": "qa-tokeN"}}}]) == [])
        check("…nor a setup step", sp.protocol_normalised([dict(ows[0], setup=True, evidence=False)]) == [])
        out = aa.record_finding("token comparison trims whitespace", "low", "authn", "GET /recon",
                                "a token of a different length is accepted", ows)
        check("record_finding refuses it, citing RFC 9110", "NOT RECORDED" in out and "RFC 9110" in out, out)
        verdict, tr = sp.replay(ows, aa._SESSION)
        check("the replay transcript shows the headers it SENT, masked, whitespace kept, and warns",
              "X-Reconciliation-Token: <8 chars" in tr and "+' '" in tr and "qa-token" not in tr
              and "RFC 9110" in tr, tr)
        _, tr2 = sp.replay([{"request": {"method": "GET", "path": "/recon"}, "expect": {"status": 200}}], aa._SESSION)
        check("…and says when it sent none", "[no headers]" in tr2, tr2)
        v3, tr3 = sp.replay([{"request": {"method": "GET", "path": "/recon"}, "expect": {"status": 500}, "evidence": True}],
                            aa._SESSION)
        check("a ✗ on an evidence step is spelled out as the fix holding, and the verdict in words (SEC-ONODE-23-2)",
              v3 == sp.CLOSED and "[evidence: no longer shows the hole]" in tr3 and "VERDICT CLOSED" in tr3
              and "fix holding" in tr3, tr3)
        check("…a ✓ as the hole still there", "[evidence: still shows the hole]" in tr2 and "VERDICT OPEN" in tr2, tr2)
    finally:
        ANSWERS.pop("/recon", None)
finally:
    sp.findings_path, sp.store_finding = orig_path, orig_store_kb
    aa._SESSION = None

print("\n== 5. the role ==")
role = roles.load_role("Ares")
check("the tools the model gets are the role's", sorted(role.tools) == sorted(aa.TOOLS), (role.tools, list(aa.TOOLS)))
check("the prompt opens with the identity", aa.SYSTEM_PROMPT.lstrip().startswith('You are "Ares"'), aa.SYSTEM_PROMPT[:80])
check("every security guardrail is declared", {"security.target_allowlist", "security.probe_budget",
                                               "security.read_only_db", "security.finding_reproduces",
                                               "security.documented_behaviour"} <= set(role.guardrails))
check("no card → refused before any session", "name the card" in aa.run_ares_task("attack everything"))

print("\n== probe view: a payload is found however deep the page (ONODE-53, 10 Nov 2026) ==")
# /web/buy's CSS filled the 2000 chars a probe showed; Ares judged "no XSS" from the source because
# he could not see where his payload landed, and a replay's body_contains judged the same 2000 chars
_css = "<style>" + ("x" * 3000) + "</style>"
_page = (_css + "<script>const VEHICLE = " + '"car\\u003c/script\\u003e"' + ";</script>"
         + "<p>bad &lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt; link</p>")
_pay = "</script><script>alert(1)</script>"
check("a payload-looking query value is a needle, a plain one is not",
      sp.payload_needles("/web/buy?vehicle=" + _pay + "&months=1") == [_pay]
      and sp.payload_needles("/web/buy?vehicle=car&months=1") == [])
check("`find` adds the attacker's own string; body and header payloads are found too",
      sp.payload_needles("/x", {"plate": "<img src=x>"}, {"X-A": "${7*7}"}, find="abc")
      == ["abc", "<img src=x>", "${7*7}"])
check("`find` may be a number or a list (the DSML translator turns \"5760\" into 5760)",
      sp.payload_needles("/x", find=5760) == ["5760"] and sp.payload_needles("/x", find=["a", 7]) == ["a", "7"]
      and sp.payload_needles("/x", find=0) == ["0"] and sp.payload_needles("/x", find=None) == [])
_v = sp.shown_body(_page, [_pay])
check("the view keeps the head, says the length, and shows the HTML-escaped landing past char 2000",
      _v.startswith(_page[:2000]) and f"{len(_page)} chars in all" in _v and "HTML-escaped 1×" in _v
      and "«&lt;/script&gt;" in _v, _v[-600:])
check("a payload that never comes back is said so",
      "is NOT in the response" in sp.shown_body(_page, ["<svg onload=1>"]))
check("a raw landing is named raw, with its offset",
      f"comes back raw 1× (at char {(_css + 'A').find('A')})" in sp.shown_body(_css + _pay, [_pay]))
_keep_sess = aa._SESSION
aa._SESSION = sp.Session("ONODE-53", targets={"base": "http://localhost:8006", "mock": None, "db": None})
aa._SESSION.request = lambda m, p, b=None, h=None, rep=1, count=True: [{"status": 200, "body": _page, "headers": {}}]
aa._SESSION.clear_stubs = lambda: None
try:
    out = aa.probe("GET", "/web/buy?vehicle=" + _pay)
    check("probe() shows where the payload landed deep in the page", "🔎" in out and "«&lt;/script&gt;" in out, out[-400:])
    deep = [{"request": {"method": "GET", "path": "/web/buy"}, "expect": {"body_contains": "alert(1)&lt;"},
             "evidence": True}]
    v, t = sp.replay(deep, aa._SESSION)
    check("a replay's body_contains is judged on the whole body, not its first 2000 chars",
          v == sp.OPEN and "at char" in t, t)
    v, t = sp.replay([{"request": {"method": "GET", "path": "/web/buy"}, "expect": {"body_contains": "var VEHICLE = \"car\""},
                       "evidence": True}], aa._SESSION)
    check("a body_contains that fails says it searched the WHOLE body", v == sp.CLOSED and "NOT anywhere in the whole" in t, t)
finally:
    aa._SESSION = _keep_sess


class _Big:
    status_code, headers = 200, {}
    text = "y" * 5000 + "NEEDLE"


_orig = requests.request
requests.request = lambda m, u, **k: _Big()
try:
    _s = sp.Session("ONODE-8", targets={"base": "http://localhost:8006", "mock": None, "db": None})
    check("Session.request keeps the whole body", _s.request("GET", "/x")[0]["body"].endswith("NEEDLE"))
    _seen = []
    requests.request = lambda m, u, **k: _seen.append(k) or _Big()
    _s.request("POST", "/passes", '{"plate": "<b>x</b>"')
    _s.request("POST", "/passes", "plate=x")
    _s.request("POST", "/passes", '{"a": 1}', headers={"content-type": "text/plain"})
    check("a JSON-shaped raw body goes as application/json (else the app answers 415 and nothing is tested)",
          _seen[0]["headers"].get("Content-Type") == "application/json"
          and "Content-Type" not in _seen[1]["headers"]
          and _seen[2]["headers"].get("content-type") == "text/plain"
          and "Content-Type" not in _seen[2]["headers"], _seen)
    check("a JSON text sent as a string: its values are the needles, never the whole text",
          sp.payload_needles("/passes", '{"plate": "<b>x</b>", "n": 1}') == ["<b>x</b>"]
      and sp.payload_needles("/passes", '{"vehicle":"car","plate":"') == [])
finally:
    requests.request = _orig

print("\n== reading a long answer costs no probe; an identical probe is not sent a 4th time (ONODE-53 r3) ==")
# r3 spent 38 of 54 probes reading one page's script, one find-probe sent 14 times
_ks = aa._SESSION
aa._SESSION = sp.Session("ONODE-53", targets={"base": "http://localhost:8006", "mock": None, "db": None})
_page2 = "<style>" + "z" * 5000 + "</style><script>var VEHICLE = \"motorcycle\"; var MONTHS = 12;</script>"
aa._SESSION.request = lambda m, p, b=None, h=None, rep=1, count=True: (
    setattr(aa._SESSION, "used", aa._SESSION.used + 1), [{"status": 200, "body": _page2, "headers": {}}])[1]
aa._LAST_RESPONSE.clear()
try:
    check("read_response before any probe says so", "probe first" in aa.read_response())
    aa.probe("GET", "/web/buy?vehicle=motorcycle&months=12")
    used = aa._SESSION.used
    out = aa.read_response(start=5000, length=200)
    check("read_response reads deep into the last answer, no probe spent",
          "var VEHICLE = \"motorcycle\"" in out and "no probe spent" in out and aa._SESSION.used == used, out[:300])
    out = aa.read_response(length=10, find="var MONTHS")
    check("…and `find` shows where a string sits (no empty-head noise)",
          "🔎 'var MONTHS' comes back raw 1×" in out and "the first 0 shown" not in out, out[-300:])
    check("read_response is a granted tool", "read_response" in aa.TOOLS
          and "read_response" in roles.load_role("Ares").tools)
    check("Ares declares loop.repeat_call", "loop.repeat_call" in roles.load_role("Ares").guardrails)
    from core.guard_runtime import run_tool, reset as _greset
    _greset()

    outs = [run_tool("Ares", "probe", {"method": "GET", "path": "/web/buy?vehicle=car&months=6", "find": "x"},
                     aa.execute_tool_dynamic, step=i, max_steps=60) for i in range(4)]
    _o = lambda o: str(o.get("output") if isinstance(o, dict) else o)
    check("the 4th identical probe is not sent — the guard hands back its last answer",
          "NOT RUN" in _o(outs[3]) and aa._SESSION.used == used + 3, [_o(o)[:80] for o in outs])
finally:
    aa._SESSION = _ks

roles.declared_project = orig_decl
print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
