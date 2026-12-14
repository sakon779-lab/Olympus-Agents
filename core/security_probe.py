"""The red team's hands — every request Ares makes goes through here, and so does every replay.

Rules that are CODE, not a prompt (4 Nov 2026, Ares's first day):

  security.target_allowlist  a request goes only to a target the project declares
                             (`.olympus/project.json` "security": {"targets": [...]}, else its QA
                             deploy url), only to a local host unless ARES_ALLOW_HOSTS names it,
                             and only as a PATH on that target — an absolute URL is refused. The
                             red team never reaches production because nothing here can address it.
  security.probe_budget      at most ARES_MAX_PROBES requests per run (default 150) and at most
                             ARES_MAX_BURST repeats of one request (default 20): rate-limit probes
                             yes, a denial of service no.
  security.read_only_db      the QA database is readable for evidence (did the declined purchase
                             still write a row?) and only readable: one SELECT, nothing else.
  security.finding_reproduces a finding is recorded only if its steps, replayed from scratch, show
                             what it claims. A finding that does not reproduce is a hypothesis.

A finding's steps are data, not prose, so anyone can replay them with no LLM
(`python -m tools.replay_finding <id>`): Aegis to confirm a fix, the nightly regression to keep a
closed hole closed.
    {"arm":  {"method": "POST", "path": "/charge", "status": 200, "body": {...}}}   stub the gateway
    {"request": {"method": "GET", "path": "/passes/1", "body": {...}, "headers": {...}},
     "expect": {"status": 200, "body_contains": "..."}}
    {"sql": "SELECT count(*) FROM passes WHERE plate = 'X'", "expect": {"value": 1}}
"""
import json
import logging
import os
import re
import uuid
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger("SecurityProbe")

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
SEVERITIES = ("critical", "high", "medium", "low", "info")


class Refused(Exception):
    """A request a guardrail will not send."""


def _allowed_hosts() -> set:
    extra = {h.strip().lower() for h in os.getenv("ARES_ALLOW_HOSTS", "").split(",") if h.strip()}
    return LOCAL_HOSTS | extra


def targets_for(issue_key: str) -> Dict:
    """{"base": url, "mock": url|None, "db": uri|None} the project lets the red team touch."""
    from core.config import env_value
    from core.roles import declared_project
    proj = declared_project(issue_key) or {}
    sec = proj.get("security") if isinstance(proj.get("security"), dict) else {}
    deploy = proj.get("deploy") if isinstance(proj.get("deploy"), dict) else {}
    # the project's own SECURITY stack first (core/environments): the red team breaks things on
    # purpose and must never do it on the stack the parallel functional suite runs on
    sec_env = (proj.get("environments") or {}).get("security") if isinstance(proj.get("environments"), dict) else None
    if isinstance(sec_env, dict) and sec_env.get("url"):
        base = str(sec_env["url"]).rstrip("/")
        host = (urlparse(base).hostname or "").lower()
        if host not in _allowed_hosts():
            raise Refused(f"{issue_key}: security environment {base} is not a local QA host")
        return {"base": base, "mock": (sec_env.get("mock_url") or "").rstrip("/") or None,
                "db": sec_env.get("db_url") or None}
    declared = sec.get("targets") or ([deploy["url"]] if deploy.get("url") else [])
    if not declared:
        raise Refused(f"{issue_key}: the project declares no security target and no QA deploy url — "
                      f"add \"security\": {{\"targets\": [\"http://localhost:<port>\"]}} to "
                      f".olympus/project.json. Refusing to guess where to attack.")
    base = str(declared[0]).rstrip("/")
    host = (urlparse(base).hostname or "").lower()
    if host not in _allowed_hosts():
        raise Refused(f"{issue_key}: target {base} is not a local QA host ({sorted(LOCAL_HOSTS)}); "
                      f"a remote target needs ARES_ALLOW_HOSTS set by a human on this machine.")
    prefix = issue_key.split("-")[0].upper()
    return {"base": base, "mock": (deploy.get("mock_url") or "").rstrip("/") or None,
            "db": env_value(f"SCHEMA_DB_{prefix}") or None}


RED_TEAM_MODES = ("per-card", "nightly", "off")


def red_team_policy(issue_key: str) -> Dict:
    """When the red team runs for this card's project, and whether its fixes start on their own.

    `.olympus/project.json` "security": {"red_team": "per-card" | "nightly" | "off",
    "auto_fix": false}. per-card = Ares attacks each card after its tests pass, AND the nightly
    sweep; nightly = only the sweep; off = never. Undeclared → per-card when the project has a
    target the red team may touch (security.targets or deploy.url), else off — never guessed.
    `auto_fix` (default false): Aegis's fix card starts its own design round instead of waiting
    for a person. false | true (every severity) | a severity name = that severity and above
    ("high" = critical + high). Returned normalised: False or the lowest severity it admits.
    Even then `auto_fix_decision` keeps a finding for a person when no attacker can reach it
    alone or the DESIGN is the hole (documented_by). ARES_PER_CARD=0 on this machine turns every per-card run into nightly-only.
    `nightly_sweep` (default true, 6 Nov 2026): false = this project is left out of the nightly
    Ares sweep (the one LLM spend of the night, ~$0.05 for ONODE) while its per-card attacks and
    the free nightly replay of its closed findings go on. The user chose it for ONODE."""
    from core.roles import declared_project
    proj = declared_project(issue_key) or {}
    sec = proj.get("security") if isinstance(proj.get("security"), dict) else {}
    mode = str(sec.get("red_team") or "").strip().lower()
    if mode and mode not in RED_TEAM_MODES:
        raise ValueError(f"{issue_key}: security.red_team = {mode!r} — expected one of "
                         f"{RED_TEAM_MODES}")
    if not mode:
        try:
            targets_for(issue_key)
            mode = "per-card"
        except Refused:
            mode = "off"
    if mode == "per-card" and os.getenv("ARES_PER_CARD", "1").strip() == "0":
        mode = "nightly"
    raw = sec.get("auto_fix", False)
    if raw is True:
        auto = SEVERITIES[-1]
    elif raw in (False, None):
        auto = False
    elif isinstance(raw, str) and raw.strip().lower() in SEVERITIES:
        auto = raw.strip().lower()
    else:
        raise ValueError(f"{issue_key}: security.auto_fix = {raw!r} — expected true, false or one of "
                         f"{SEVERITIES} (that severity and above)")
    return {"mode": mode, "auto_fix": auto,
            "nightly_sweep": sec.get("nightly_sweep") is not False}





def _shown_headers(headers) -> str:
    """The headers a replayed request SENT, for the transcript — values masked (they may be
    credentials) but their length and surrounding whitespace kept. SEC-ONODE-42-1 (9 Nov 2026):
    the line read "GET /passes/reconciliation → 200", Aegis took it for an UNAUTHENTICATED call
    and triaged a working guard HIGH; the request carried the token."""
    if not isinstance(headers, dict) or not headers:
        return " [no headers]"
    return " [" + "; ".join(f"{k}: {_masked(v)}" for k, v in headers.items()) + "]"


def _masked(value) -> str:
    """A header value as `<n chars ab…yz>` with any surrounding whitespace shown outside it."""
    v = str(value)
    core = v.strip(" 	")
    lead, trail = v[:len(v) - len(v.lstrip(" 	"))], v[len(v.rstrip(" 	")):]
    inner = (core[:3] + "…" + core[-2:]) if len(core) > 8 else "•" * len(core)
    return ((repr(lead) + "+") if lead else "") + f"<{len(core)} chars {inner}>" + (("+" + repr(trail)) if trail else "")


def protocol_normalised(steps) -> List[str]:
    """What the evidence sends that HTTP itself erases before any application sees it: a header
    value with leading or trailing whitespace. RFC 9110 §5.5 — optional whitespace around a field
    value is not part of it, and every parser (Node's included) strips it. SEC-ONODE-42-1 (9 Nov
    2026): "qa-reconciliation-token " (a trailing space) answered 200, read as "the comparison
    trims"; the app compared raw bytes, it simply never saw the space."""
    out = []
    for st in normalize_steps(steps) if isinstance(steps, list) else []:
        req = st.get("request") if isinstance(st, dict) else None
        if not isinstance(req, dict) or st.get("setup"):
            continue
        for name, value in (req.get("headers") or {}).items():
            if isinstance(value, str) and value != value.strip(" \t"):
                out.append(f"{req.get('method', '?')} {req.get('path', '?')} header {name}: {_masked(value)}")
    return out


def auto_fix_decision(policy: Dict, finding: Dict):
    """(starts_now, reason) for a fix card: does it start its own design round, or wait for a
    person? The project's `security.auto_fix` names the lowest severity that starts on its own;
    below it, a person reads the card first. Whatever the severity, a person decides when:
      - no attacker reaches it alone (precondition `dependency_misbehaves`) — SEC-ONODE-15-1: the
        breaker opened because Ares armed the gateway to fail, which is the breaker doing its job;
      - the finding says the DESIGN is the hole (`documented_by`) — a fix changes delivered,
        designed behaviour, a business decision (SEC-ONODE-16-2 was a designed 409 called a hole).
    Of ONODE's first 10 findings 3 were false positives; these are the shapes they had."""
    auto = (policy or {}).get("auto_fix")
    sev = str((finding or {}).get("severity") or "").lower()
    if not auto:
        return False, "security.auto_fix is off for this project"
    if sev not in SEVERITIES:
        return False, f"severity {sev or '?'} is not one auto_fix can rank"
    if SEVERITIES.index(sev) > SEVERITIES.index(auto):
        return False, f"severity {sev} is below security.auto_fix ({auto} and above)"
    if (finding or {}).get("precondition") and finding.get("precondition") != ATTACKER:
        return False, "no attacker reaches it alone (it needs a dependency to misbehave)"
    t = (finding or {}).get("triage")
    if isinstance(t, dict) and t.get("verdict") != "confirmed":
        # the second check did not confirm it (security.triage_facts) — a person reads it first
        return False, f"the blue team's second check says {t.get('verdict')}: {str(t.get('reason') or '')[:160]}"
    if (finding or {}).get("documented_by"):
        return False, ("it says the DESIGN is the hole (documented_by "
                       f"{', '.join(map(str, finding['documented_by']))}) — changing designed behaviour is a person's call")
    return True, f"severity {sev} is within security.auto_fix ({auto} and above)"



BODY_KEEP = int(os.getenv("ARES_BODY_KEEP", "200000"))
SHOW_HEAD = 2000          # what a probe shows of the body's start
SHOW_WINDOW = 240         # chars shown either side of each place a payload lands
SHOW_HITS = 3             # places shown per payload

_PAYLOADISH = re.compile(r"[<>\"'`{}$;|&]|script|\.\./|%[0-9a-f]{2}", re.I)


def payload_needles(path: str, body=None, headers=None, find=None) -> List[str]:
    """The strings worth looking for in the answer: `find` (the attacker's own), plus every query /
    body / header value that looks like a payload (markup, quotes, template or path syntax)."""
    from urllib.parse import parse_qsl, urlsplit
    vals: List[str] = []
    # `find` may arrive as a number: the DSML translator json-parses "5760" to 5760, and
    # `list(5760)` crashed the probe (ONODE-53 r3, 10 Nov 2026) — any scalar is one string
    for f in (list(find) if isinstance(find, (list, tuple, set)) else ([] if find is None else [find])):
        if str(f):
            vals.append(str(f))
    try:
        vals += [v for _, v in parse_qsl(urlsplit(str(path or "")).query, keep_blank_values=True)
                 if len(v) >= 4 and _PAYLOADISH.search(v)]
    except ValueError:
        pass

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str) and len(x) >= 4 and _PAYLOADISH.search(x) and "{{repeat:" not in x:
            vals.append(x)
    if isinstance(body, str):
        try:                     # a JSON text sent as a string: its values, not the whole text
            body = json.loads(body)
        except ValueError:
            body = None if body.lstrip()[:1] in ("{", "[") else body
    walk(body)
    walk(list((headers or {}).values()))
    return list(dict.fromkeys(vals))[:6]


def _variants(needle: str) -> List[tuple]:
    """How a payload can come back: raw, HTML-escaped, JSON-escaped — escaped is the answer an
    XSS probe needs as much as raw."""
    import html as _html
    out = [("raw", needle)]
    for label, v in (("HTML-escaped", _html.escape(needle, quote=True)),
                     ("HTML-escaped (quotes kept)", _html.escape(needle, quote=False)),
                     ("JSON-escaped", json.dumps(needle)[1:-1]),
                     ("JSON-escaped (</ as <\\/)", json.dumps(needle)[1:-1].replace("</", "<\\/")),
                     ("JSON unicode-escaped", json.dumps(needle, ensure_ascii=True)[1:-1]
                      .replace("<", "\\u003c").replace(">", "\\u003e"))):
        if v != needle and all(v != o for _, o in out):
            out.append((label, v))
    return out


def shown_body(body, needles: Optional[List[str]] = None, head: int = SHOW_HEAD) -> str:
    """The body as a probe shows it: its first `head` chars, its total length when longer, and for
    every payload the places it landed — raw or escaped — with the text around each."""
    text = str(body or "")
    out = text[:head]
    if len(text) > head:
        out += f"\n… [{len(text)} chars in all; the first {head} shown]"
    for n in needles or []:
        found = False
        for label, v in _variants(n):
            idx, at = [], text.find(v)
            while at != -1 and len(idx) < 50:
                idx.append(at)
                at = text.find(v, at + 1)
            if not idx:
                continue
            found = True
            out += (f"\n🔎 {n[:80]!r} comes back {label} {len(idx)}× "
                    f"(at char {', '.join(str(i) for i in idx[:8])}{', …' if len(idx) > 8 else ''})")
            for i in idx[:SHOW_HITS]:
                a, b = max(0, i - SHOW_WINDOW), min(len(text), i + len(v) + SHOW_WINDOW)
                out += f"\n   [{a}..{b}] …{text[a:i]}«{text[i:i + len(v)]}»{text[i + len(v):b]}…"
        if not found:
            out += f"\n🔎 {n[:80]!r} is NOT in the response (raw, HTML- or JSON-escaped)"
    return out


# A long value is DESCRIBED, never typed: `{{repeat:A:5000}}` anywhere in a path, a body, a header
# or a stub's answer becomes "A" × 5000 when the request is built — in a probe and in every replay
# of a recorded step. The playbook says "very long strings" and the only way to send one was to
# type it: 25 of Ares's 1,565 recorded replies (4–10 Nov 2026) were a run of one character that
# hit the output limit before the action closed, and four rounds ended there (ONODE-8 r3, 17, 46,
# 48 — "Stalled: 3 turns with no action JSON").
MAX_PAYLOAD = int(os.getenv("ARES_MAX_PAYLOAD", "1000000"))
_REPEAT = re.compile(r"\{\{repeat:(.+?):(\d+)\}\}", re.DOTALL)


def expand_payload(x):
    """`{{repeat:<text>:<n>}}` → <text> × n in every string of x (dict/list walked; keys too)."""
    if isinstance(x, str):
        if "{{repeat:" not in x:
            return x

        def one(m):
            size = len(m.group(1)) * int(m.group(2))
            if size > MAX_PAYLOAD:
                raise Refused(f"{{{{repeat:…:{m.group(2)}}}}} would be {size} characters — over "
                              f"ARES_MAX_PAYLOAD={MAX_PAYLOAD}. Probe a size limit, do not flood the service.")
            return m.group(1) * int(m.group(2))
        return _REPEAT.sub(one, x)
    if isinstance(x, dict):
        return {expand_payload(k): expand_payload(v) for k, v in x.items()}
    if isinstance(x, list):
        return [expand_payload(v) for v in x]
    return x


class Session:
    """One red-team run against one project's QA target: its own X-Request-Id (so MockServer
    stubs it arms answer only its calls), its own budget."""

    def __init__(self, issue_key: str, targets: Optional[Dict] = None):
        self.issue_key = issue_key
        self.t = targets or targets_for(issue_key)
        self._real = targets is None
        if targets is None:          # a real session: never attack while a load test is measuring
            from core.environments import wait_for_exclusive
            note = wait_for_exclusive()
            if note:
                print(note)
        self.request_id = f"ares-{uuid.uuid4().hex[:12]}"
        self.max_probes = int(os.getenv("ARES_MAX_PROBES", "150"))
        self.max_burst = int(os.getenv("ARES_MAX_BURST", "20"))
        self.used = 0

    def _use(self):
        if not self._real:
            import contextlib
            return contextlib.nullcontext("")
        from core.environments import machine_use
        return machine_use(f"red team {self.issue_key}")

    # ── requests ──────────────────────────────────────────────────────────────────────────
    def _url(self, path: str) -> str:
        p = str(path or "")
        if re.match(r"^[a-z][a-z0-9+.-]*:", p, re.I) or p.startswith("//"):
            raise Refused(f"'{p}' is an absolute URL — give a PATH on the declared target "
                          f"({self.t['base']}); nothing else can be addressed.")
        if not p.startswith("/"):
            p = "/" + p
        return self.t["base"] + p

    def request(self, method: str, path: str, body=None, headers: Optional[Dict] = None,
                repeat: int = 1, count: bool = True) -> List[Dict]:
        import requests
        repeat = max(1, int(repeat or 1))
        if repeat > self.max_burst:
            raise Refused(f"repeat={repeat} exceeds ARES_MAX_BURST={self.max_burst} — probe a rate "
                          f"limit, do not flood the service.")
        if count and self.used + repeat > self.max_probes:
            raise Refused(f"probe budget spent ({self.used}/{self.max_probes}) — record what you "
                          f"have confirmed and finish.")
        path, body, headers = expand_payload(path), expand_payload(body), expand_payload(headers)
        url = self._url(path)
        # the session's X-Request-Id is what its stubs answer to: a caller-supplied one would make
        # the app reach the gateway with an id no stub knows (ONODE-8's first round: 502 on every
        # purchase after the model "chose" its own id). It always wins.
        h = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() != "x-request-id"}
        h["X-Request-Id"] = self.request_id
        out = []
        for _ in range(repeat):
            if count:
                self.used += 1
            kw = {"headers": h, "timeout": 10, "allow_redirects": False}
            if body is not None:
                if isinstance(body, (dict, list)):
                    kw["json"] = body
                else:
                    kw["data"] = str(body)
                    # a raw body that is JSON-shaped (malformed on purpose, or a JSON text the model
                    # sent as a string) goes as JSON unless the caller named a type: without one the
                    # app answers 415 and the probe tested the content-type check, nothing else
                    if str(body).lstrip()[:1] in ("{", "[") and not any(
                            k.lower() == "content-type" for k in h):
                        kw["headers"] = {**h, "Content-Type": "application/json"}
            try:
                # each probe is a SHARED use of the machine: never beside a load test's measurement,
                # and a load test waits for a probe in flight (core/environments.machine_use)
                with self._use():
                    r = requests.request(method.upper(), url, **kw)
                # the WHOLE body is kept (capped by ARES_BODY_KEEP): a replay's body_contains and
                # the shown view both judge it. It was cut at 2000 chars — ONODE-53 (10 Nov 2026):
                # /web/buy's CSS alone fills that, Ares could not see where his payload landed and
                # judged "no XSS" from the source, and a replay of a reflection past char 2000
                # would have read CLOSED.
                out.append({"status": r.status_code, "body": r.text[:BODY_KEEP],
                            "headers": {k: v for k, v in r.headers.items()
                                        if k.lower() in ("content-type", "location", "retry-after",
                                                         "x-ratelimit-remaining", "server")}})
            except Exception as e:  # noqa: BLE001 — a dead target is an observation, not a crash
                out.append({"status": None, "body": f"request error: {type(e).__name__}: {e}"[:400],
                            "headers": {}})
        return out

    def arm(self, method: str, path: str, status: int, body=None) -> str:
        """Stub an external service on the project's MockServer, for THIS session's calls only."""
        import requests
        if not self.t.get("mock"):
            raise Refused("the project declares no mock_url — there is no external service to stub")
        # a new answer REPLACES the old one: MockServer keeps every expectation and answers with
        # the first armed, so "now the gateway declines" kept answering SUCCESS (ONODE-8's first
        # round recorded a declined charge that bought a pass — it was the stale stub)
        body = expand_payload(body)
        match = {"method": method.upper(), "path": path, "headers": {"X-Request-Id": [self.request_id]}}
        requests.put(self.t["mock"] + "/mockserver/clear", json=match, timeout=10)
        exp = {"httpRequest": match,
               "httpResponse": {"statusCode": int(status),
                                "headers": {"Content-Type": ["application/json"]},
                                **({} if body is None else {"body": json.dumps(body)})}}
        r = requests.put(self.t["mock"] + "/mockserver/expectation", json=exp, timeout=10)
        return f"armed {method.upper()} {path} → {status}" if r.status_code in (200, 201) \
            else f"MockServer refused the stub: HTTP {r.status_code} {r.text[:200]}"

    def clear_stubs(self) -> None:
        import requests
        if self.t.get("mock"):
            try:
                requests.put(self.t["mock"] + "/mockserver/clear",
                             json={"headers": {"X-Request-Id": [self.request_id]}}, timeout=10)
            except Exception:  # noqa: BLE001
                pass

    def sql(self, query: str):
        """One read-only SELECT on the QA database → list of rows (as dicts)."""
        q = (query or "").strip().rstrip(";").strip()
        if ";" in q or not re.match(r"^(select|with)\b", q, re.I) or re.search(
                r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|copy|call|do)\b",
                re.sub(r"'[^']*'", "''", q), re.I):
            raise Refused("query_db reads only: one SELECT, no writes, no second statement.")
        if not self.t.get("db"):
            raise Refused(f"no SCHEMA_DB_{self.issue_key.split('-')[0].upper()} on this machine — "
                          f"the QA database cannot be read")
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(self.t["db"], connect_timeout=5)
        try:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(q)
                return [dict(r) for r in cur.fetchmany(50)]
        finally:
            conn.close()


# ── replay: a finding is its steps, re-run from scratch ────────────────────────────────────
OPEN, CLOSED, INCONCLUSIVE = "open", "closed", "inconclusive"


def normalize_steps(steps: List[Dict]) -> List[Dict]:
    """A request step's `stub` (the probe tool's own shape) becomes the `arm` step before it.

    SEC-ONODE-16-2 (8 Nov 2026): Ares recorded `{"request": …, "stub": {… "txn_id": "txn-zq1"}}`.
    The replay read only `arm` steps, so the stub was never armed — the record-time replay passed on
    the stub and the row his own probes had left, and Aegis's replay on the fresh stack read CLOSED.
    One shape for every reader: the constant-id check, the reachability replay and the replay."""
    out = []
    for st in steps or []:
        if isinstance(st, dict) and isinstance(st.get("stub"), dict) and "request" in st:
            st = dict(st)
            out.append({"arm": st.pop("stub")})
        out.append(st)
    return out


def replay(steps: List[Dict], session: Session) -> tuple:
    """(verdict, transcript): OPEN = every expectation still holds (the hole is there) · CLOSED =
    none does (the fix holds) · INCONCLUSIVE = some do — never read as closed.

    `{{run}}` anywhere in the steps becomes a value fresh to THIS replay (6 hex chars). Evidence
    keyed on a constant is not repeatable: SEC-ONODE-8-1 counted plate 'ZEMPTY9', every replay
    bought another, the count drifted to 2 and the replay said CLOSED over a hole still open."""
    run = uuid.uuid4().hex[:6].upper()
    steps = json.loads(json.dumps(normalize_steps(steps), ensure_ascii=False).replace("{{run}}", run))
    # from scratch = no stub answers but the ones these steps arm (the probes before a
    # record_finding leave theirs armed under the same X-Request-Id)
    session.clear_stubs()
    # A step marked `"setup": true` sets the scene (the victim's purchase, a row count that is the
    # same before and after the fix): it must still hold — else the replay proves nothing and is
    # INCONCLUSIVE — but it never decides OPEN vs CLOSED. SEC-ONODE-23-1 (7 Nov 2026): its first
    # purchase (201) and its row count held on the fixed system as they did on the broken one, so
    # the replay could only ever say INCONCLUSIVE over a hole that was closed.
    lines, results, setup_failed, unanswered = [], [], [], []
    for i, st in enumerate(steps, 1):
        if "arm" in st:
            a = st["arm"]
            lines.append(f"{i}. {session.arm(a.get('method', 'POST'), a['path'], a.get('status', 200), a.get('body'))}")
            continue
        if "sql" in st:
            rows = session.sql(st["sql"])
            got = list(rows[0].values())[0] if rows and len(rows[0]) == 1 else rows
            want = (st.get("expect") or {}).get("value", "__none__")
            ok = want == "__none__" or got == want or str(got) == str(want)
            if want != "__none__":
                (setup_failed.append(i) if not ok else None) if st.get("setup") else results.append(ok)
            lines.append(f"{i}. SQL → {json.dumps(got, default=str)[:200]}"
                         + ("" if want == "__none__" else f"  (want {want}) {'✓' if ok else '✗'}{_role(st, ok)}"))
            continue
        rq = st.get("request") or {}
        res = session.request(rq.get("method", "GET"), rq.get("path", "/"), rq.get("body"),
                              rq.get("headers"), int(rq.get("repeat", 1)), count=False)[-1]
        exp = st.get("expect") or {}
        ok = True
        # NO ANSWER IS NOT AN ANSWER. A request that got no response (the stack is down, the port
        # refuses) matches no `want` — and every ✗ on an evidence step reads as "the hole is gone".
        # 17 Nov 2026: Docker was stopped, and `replay_finding SEC-ONODE-66-1` said VERDICT CLOSED
        # over three ConnectionErrors; a fix card finishing QA at that moment would have closed its
        # finding on a dead server.
        if res.get("status") is None and "status" in exp:
            unanswered.append(i)
        if "status" in exp:
            ok = ok and res["status"] == int(exp["status"])
        if "body_contains" in exp:
            ok = ok and str(exp["body_contains"]) in str(res["body"])
        if exp:
            if st.get("setup"):
                if not ok:
                    setup_failed.append(i)
            else:
                results.append(ok)
        hdrs = _shown_headers(rq.get("headers"))
        where = ""
        if "body_contains" in exp:
            needle = str(exp["body_contains"])
            at = str(res["body"]).find(needle)
            if at == -1:
                # said in words: Ares (ONODE-53 r3) read a 160-char line as "the replay only checks
                # the first 2000 chars" and blamed the tool for a hole that was not there
                where = f" [{needle[:60]!r} is NOT anywhere in the whole {len(str(res['body']))}-char body]"
            elif at > 160 - len(needle):
                a = max(0, at - 80)
                where = f" [at char {at}: …{str(res['body'])[a:at + len(needle) + 80]}…]"
        lines.append(f"{i}. {rq.get('method', 'GET')} {rq.get('path')}{hdrs} → {res['status']} "
                     f"{str(res['body'])[:160]}{where}"
                     + (f"  {'✓' if ok else '✗'} {exp}{_role(st, ok)}" if exp else ""))
    session.clear_stubs()
    erased = protocol_normalised(steps)
    if erased:
        lines.append("   ⚠️ HTTP strips the whitespace around a header value before the app runs (RFC 9110 "
                     "§5.5): " + "; ".join(erased[:3]) + " — the app saw the value WITHOUT it.")
    if unanswered:
        verdict = INCONCLUSIVE           # nothing was observed: a dead target proves nothing either way
        lines.append(f"   step(s) {unanswered} got NO RESPONSE (the target did not answer — is the stack up?). "
                     f"A request that was never answered shows neither the hole nor the fix.")
    elif setup_failed:
        verdict = INCONCLUSIVE           # the scene was not set: the evidence steps prove nothing
        lines.append(f"   setup step(s) {setup_failed} did not hold — the replay could not set the scene")
    elif not results:
        verdict = INCONCLUSIVE           # nothing was claimed, nothing can be judged
    elif all(results):
        verdict = OPEN
    elif not any(results):
        verdict = CLOSED
    else:
        verdict = INCONCLUSIVE
    lines.append("   " + _VERDICT_WORDS[verdict])
    return verdict, f"(this replay's {{{{run}}}} = {run})\n" + "\n".join(lines)


# What a ✓/✗ MEANS. Every `expect` is what the HOLE looked like when it was recorded, so a ✗ on
# an evidence step is the fix working. SEC-ONODE-23-2 (9 Nov 2026): "SQL → 1 (want 0) ✗" — the
# unique index now exists, the hole needed 0 — and Aegis read it as an unstable replay and
# "closure NOT certified". The transcript now says it in words.
_VERDICT_WORDS = {
    "open": "VERDICT OPEN — every evidence step still shows the hole (each `want` is what the hole looked like).",
    "closed": "VERDICT CLOSED — no evidence step shows the hole any more: each `want` is what the HOLE "
              "looked like, so ✗ there means the system no longer does it. That is the fix holding.",
    "inconclusive": "VERDICT INCONCLUSIVE — some evidence still shows the hole and some does not, or the "
                    "scene (setup steps) could not be set. Never read as closed.",
}


def _role(step: Dict, ok: bool) -> str:
    if step.get("setup"):
        return "  [setup: scene set]" if ok else "  [setup: scene NOT set]"
    return "  [evidence: still shows the hole]" if ok else "  [evidence: no longer shows the hole]"


# ── who can perform the steps? ─────────────────────────────────────────────────────────────
ATTACKER, DEPENDENCY = "attacker", "dependency_misbehaves"


def reachability(steps: List[Dict], session: "Session") -> tuple:
    """(ATTACKER | DEPENDENCY, why). A replay proves the EFFECT; it does not prove an attacker can
    cause it. `arm` steps make a dependency answer the way the finding needs — something no real
    attacker controls. So the steps are replayed once more WITHOUT them: still OPEN → requests
    anyone can send cause it (ATTACKER); not → it needs the dependency to misbehave (DEPENDENCY).
    Steps with no `arm` are attacker-only by construction."""
    steps = normalize_steps(steps)
    if not any(isinstance(st, dict) and "arm" in st for st in steps or []):
        return ATTACKER, "no step arms a dependency"
    bare = [st for st in steps if not (isinstance(st, dict) and "arm" in st)]
    verdict, _ = replay(bare, session)
    if verdict == OPEN:
        return ATTACKER, "it still reproduces with every `arm` step removed"
    return DEPENDENCY, (f"without the `arm` steps the replay is {verdict.upper()} — the effect "
                        f"needs the dependency to answer as the stub did")


_UNDOCUMENTED_CLAIM = re.compile(
    r"undocumented|not documented|no (design )?contract|not in the (design )?contract|never specified|"
    r"unspecified|contract (lists|declares|says|mentions) no|(lists|declares) no \d{3}|"
    r"no contract,? client", re.I)


def claims_undocumented(*texts) -> bool:
    """Does the finding say what it shows is something no contract describes?"""
    return bool(_UNDOCUMENTED_CLAIM.search(" ".join(str(t or "") for t in texts)))


def _path_matches(pattern: str, path: str) -> bool:
    rx = re.sub(r"(:\w+|\{[^}]+\})", "[^/]+", re.escape(str(pattern or "")).replace(r"\:", ":")
                .replace(r"\{", "{").replace(r"\}", "}"))
    return bool(re.fullmatch(rx, str(path or "").split("?")[0]))


def documented_behaviour(steps: List[Dict], issue_key: str, contracts: Dict = None,
                         values: bool = False) -> List[str]:
    """Where the project's contracts DESIGN what the finding's evidence steps show.

    Every delivered contract counts, not only the attacked card's: behaviour accretes card by card.
    SEC-ONODE-16-2 (8 Nov 2026) called POST /passes's 409 "txn_id already used for a different
    purchase" and the 'MISMATCH' audit outcome undocumented because ONODE-16's contract has
    neither — ONODE-29 (E/B: the 409) and ONODE-31 (B9-B: MISMATCH) designed both, and the attack
    surface Ares read was cut at 12000 characters before them.
      - an evidence request expecting an error status an endpoint's error_contract declares (with
        its body fragment, when the step names one)
      - with `values`, an evidence SQL's quoted literal a contract's rules / schema / edge cases
        name — asked only of a finding that CLAIMS undocumented: 'SUCCESS' is named by every
        payment contract, and a finding that counts SUCCESS rows claims nothing about the value."""
    if contracts is None:
        from core.contract_store import contract_from_git, delivered_contracts
        key = (issue_key or "").strip().upper()
        contracts = {k: c for k, c, _t in delivered_contracts(key)}
        own = contract_from_git(key) if key else None
        if own:
            contracts[key] = own
    from core.test_obligations import id_of
    cites: List[str] = []

    def add(c):
        if c not in cites:
            cites.append(c)
    for st in normalize_steps(steps):
        if not isinstance(st, dict) or st.get("setup") or not st.get("expect"):
            continue
        exp = st["expect"]
        if isinstance(st.get("request"), dict) and "status" in exp:
            try:
                status = int(exp["status"])
            except (TypeError, ValueError):
                continue
            rq = st["request"]
            if status < 400:
                # a SUCCESS the contract designs, named by the text the step looks for: SEC-ONODE-50-1
                # (9 Nov 2026) recorded "calibration" — GET /web/buy → 200 'ONODE Parking', the page's
                # own heading — as a finding, and Aegis opened a fix card for it. A designed 200 can
                # still be the hole (SEC-ONODE-16-1: a public read that leaks); then the finding says
                # so with documented_by, the same door as a designed error.
                want = str(exp.get("body_contains") or "").strip()
                if not want:
                    continue
                method, path = str(rq.get("method", "GET")).upper(), str(rq.get("path", ""))
                for k in sorted(contracts):
                    c = contracts[k] or {}
                    eps = [e for e in c.get("endpoints") or [] if isinstance(e, dict)
                           and str(e.get("method", "")).upper() == method and _path_matches(e.get("path"), path)]
                    if not eps:
                        continue
                    designed = [json.dumps(e.get("success"), ensure_ascii=False) for e in eps]
                    designed += [json.dumps(w.get("expected"), ensure_ascii=False)
                                 for w in c.get("worked_examples") or [] if isinstance(w, dict)]
                    for scr in ((c.get("ui") or {}).get("screens") or []):
                        for s_ in scr.get("states") or []:
                            if isinstance(s_, dict):
                                designed += [str(t) for t in s_.get("shows") or []]
                    if any(want in d for d in designed):
                        add(f"{k} success: {method} {path.split('?')[0]} → {status} with '{want[:60]}' (the designed response)")
                continue
            method, path = str(rq.get("method", "GET")).upper(), str(rq.get("path", ""))
            want = str(exp.get("body_contains") or "")
            for k in sorted(contracts):
                c = contracts[k] or {}
                eps = [e for e in c.get("endpoints") or [] if isinstance(e, dict)]
                if not any(str(e.get("method", "")).upper() == method and _path_matches(e.get("path"), path)
                           for e in eps):
                    continue
                for i, e in enumerate(c.get("error_contract") or []):
                    if not isinstance(e, dict):
                        continue
                    try:
                        if int(e.get("status")) != status:
                            continue
                    except (TypeError, ValueError):
                        continue
                    body = json.dumps(e.get("body"), ensure_ascii=False)
                    if want and want not in body and want not in str(e.get("condition")):
                        continue
                    if len(eps) > 1 and path.split("?")[0] not in str(e.get("condition")):
                        continue
                    add(f"{k} {id_of(c, 'error_contract', i)}: {status} {body[:120]}")
        if values and isinstance(st.get("sql"), str):
            lits = [x for x in re.findall(r"'([^']+)'", st["sql"])
                    if "{{run}}" not in x and not re.fullmatch(r"[\d.\-]+", x) and len(x) >= 3]
            for lit in lits:
                rx = re.compile(r"(?<![\w-])" + re.escape(lit) + r"(?![\w-])")
                for k in sorted(contracts):
                    c = contracts[k] or {}
                    for field in ("business_rules", "edge_cases", "schema_changes"):
                        for i, item in enumerate(c.get(field) or []):
                            text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                            if rx.search(text):
                                ref = id_of(c, field, i) or f"{field}[{i}]"
                                add(f"{k} {ref}: '{lit}' — {text[:110]}")
                                break
    # a designed success is the whole story only when nothing else is evidence: SEC-ONODE-14-1's 201
    # 'ACTIVE' is designed, the hole is its SQL step (two passes for one charge)
    if any(isinstance(st, dict) and not st.get("setup") and st.get("expect") and "sql" in st
           for st in normalize_steps(steps)):
        cites = [c for c in cites if " success: " not in c]
    return cites


def proves_unavailability(steps: List[Dict]) -> bool:
    """Is what the finding SHOWS the service refusing work? The last request's expected status
    is 5xx or 429 (SEC-ONODE-15-1: 503 'temporarily unavailable')."""
    reqs = [st for st in steps or [] if isinstance(st, dict) and "request" in st]
    if not reqs:
        return False
    status = (reqs[-1].get("expect") or {}).get("status")
    try:
        status = int(status)
    except (TypeError, ValueError):
        return False
    return status == 429 or 500 <= status <= 599


# ── findings: stored where people and the KB can see them ──────────────────────────────────
# ── what a round DID ─────────────────────────────────────────────────────────────────────────
# "0 new findings" is two different sentences: the red team attacked and nothing gave, or the red
# team never attacked. The chain could not tell them apart — it counted new rows in the findings
# file and logged the exit code, and run_ares.py exits 0 whatever happened. ONODE-58 (16 Nov
# 2026): Ares stalled after ONE probe and the chain wrote "Ares exited 0, 0 new finding(s)"; the
# card went Done reading as attacked-and-clean. Reading the logs back, 8 of 28 rounds had ended
# stalled, four of them (ONODE-32, 38, 46, 58) after 0–3 probes. Every round now leaves a row.
FINISHED, STALLED, OUT_OF_STEPS, HALTED, REFUSED = "finished", "stalled", "out_of_steps", "halted", "refused"
MIN_PROBES = int(os.getenv("ARES_MIN_PROBES", "5"))


def rounds_path() -> str:
    return os.path.join(os.path.dirname(findings_path()), "rounds.jsonl")


# what a round was ASKED to do (OLY-49, 14 Dec 2026): a per-card attack, a dependency proof
# (tools/vuln_prove: one advisory, often settled in a few probes), or the nightly sweep. Without
# it a reader took three proofs' 5-12 probes for shallow card attacks. Set by the process that
# starts Ares (run_agent_process kind= → ARES_ROUND_KIND); a person's `python run_ares.py` = card.
ROUND_KINDS = ("card", "vuln-proof", "nightly")


def record_round(issue_key: str, job_id: str, outcome: str, probes: int, steps: int,
                 findings: List[str], detail: str = "", kind: str = None) -> Dict:
    kind = kind or os.getenv("ARES_ROUND_KIND") or "card"
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "issue_key": issue_key, "kind": kind,
           "job_id": job_id, "outcome": outcome, "probes": int(probes or 0), "steps": int(steps or 0),
           "findings": list(findings or []), "detail": str(detail or "")[:300]}
    try:
        with open(rounds_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:                                   # the round's own result still stands
        logger.warning(f"could not write the round record: {e}")
    return row


def rounds() -> List[Dict]:
    try:
        with open(rounds_path(), encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]
    except (OSError, ValueError):
        return []


def last_round(issue_key: str, after: int = 0) -> Optional[Dict]:
    """The newest round recorded for this card among the rows written AFTER the first `after`
    (= len(rounds()) taken before the process started), else None. A row count, not a clock: two
    rounds inside one second would otherwise read the older one's record as the newer one's."""
    mine = [r for r in rounds()[max(0, int(after or 0)):] if r.get("issue_key") == issue_key]
    return mine[-1] if mine else None


def round_gap(row: Optional[Dict]) -> str:
    """Why this round is NOT an attack that can be read as "nothing found" — "" when it is one.

    An attack = the model ended the round itself (or spent every step) having sent at least
    ARES_MIN_PROBES requests. A round with findings attacked, whatever ended it."""
    if not row:
        return "the round left no record (the process died or never started)"
    if row.get("findings"):
        return ""
    out, probes = row.get("outcome"), int(row.get("probes") or 0)
    if out == REFUSED:
        return f"the round was refused before any request: {row.get('detail') or 'no reason given'}"
    if out in (STALLED, HALTED):
        return (f"the round {out} after {probes} probe(s) and {row.get('steps', 0)} step(s)"
                + (f": {row['detail']}" if row.get("detail") else ""))
    if probes < MIN_PROBES:
        return f"the round ended ({out}) after only {probes} probe(s) — fewer than ARES_MIN_PROBES={MIN_PROBES}"
    return ""


def findings_path() -> str:
    from core.config import settings  # noqa: F401 — ensures the project root resolves
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(root, "logs", "security")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "findings.jsonl")


_PG_DDL = """CREATE TABLE IF NOT EXISTS security_findings (
    id VARCHAR PRIMARY KEY, issue_key VARCHAR, project VARCHAR, title TEXT, severity VARCHAR,
    category VARCHAR, endpoint VARCHAR, status VARCHAR, found_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ, fix_card VARCHAR, note TEXT, updated_at TIMESTAMPTZ DEFAULT now())"""
# 12 Dec 2026: the structured record (core/finding_record.py) — its fingerprint and the second check's verdict
_PG_ALTER = ("ALTER TABLE security_findings ADD COLUMN IF NOT EXISTS fingerprint VARCHAR",
             "ALTER TABLE security_findings ADD COLUMN IF NOT EXISTS triage_verdict VARCHAR",
             "ALTER TABLE security_findings ADD COLUMN IF NOT EXISTS blast_radius VARCHAR")


def _pg_upsert(f: Dict) -> None:
    """The Grafana copy (Postgres, next to agent_token_usage) — what the Security panels read."""
    from sqlalchemy import create_engine, text
    from core.config import settings
    eng = create_engine(settings.DATABASE_URI)
    with eng.begin() as c:
        c.execute(text(_PG_DDL))
        for alter in _PG_ALTER:
            c.execute(text(alter))
        t = f.get("triage") if isinstance(f.get("triage"), dict) else {}
        c.execute(text("""INSERT INTO security_findings (id, issue_key, project, title, severity,
                category, endpoint, status, found_at, closed_at, fix_card, note, fingerprint,
                triage_verdict, blast_radius, updated_at)
            VALUES (:id, :k, :p, :title, :sev, :cat, :ep, :st, :found, :closed, :card, :note, :fp,
                    :tv, :br, now())
            ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, severity = EXCLUDED.severity,
                status = EXCLUDED.status, closed_at = EXCLUDED.closed_at,
                fix_card = EXCLUDED.fix_card, note = EXCLUDED.note, fingerprint = EXCLUDED.fingerprint,
                triage_verdict = EXCLUDED.triage_verdict, blast_radius = EXCLUDED.blast_radius,
                updated_at = now()"""),
                  {"id": f["id"], "k": f.get("issue_key"), "p": str(f.get("issue_key", "")).split("-")[0],
                   "title": f.get("title"), "sev": f.get("severity"), "cat": f.get("category"),
                   "ep": f.get("endpoint"), "st": f.get("status"), "found": f.get("found_at"),
                   "closed": f.get("closed_at"), "card": f.get("fix_card"), "note": f.get("note"),
                   "fp": f.get("fingerprint"), "tv": t.get("verdict"),
                   "br": t.get("blast_radius") or f.get("blast_radius")})


def update_finding(fid: str, **changes) -> Dict:
    """Change a finding's fields (status, severity, fix_card, closed_at, note) in every copy:
    the log, the KB node and the Grafana table. Returns the updated finding."""
    rows = load_findings()
    hit = None
    for f in rows:
        if f.get("id") == fid:
            f.update({k: v for k, v in changes.items() if v is not None})
            hit = f
    if hit is None:
        raise KeyError(f"no finding {fid}")
    with open(findings_path(), "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(f, ensure_ascii=False, default=str) + "\n" for f in rows))
    for copy in (_kb_set, _pg_upsert):
        try:
            copy(hit)
        except Exception as e:  # noqa: BLE001 — the log is the record; the copies are views
            print(f"⚠️ finding {fid}: {copy.__name__} failed: {str(e)[:160]}")
    return hit


def _kb_set(f: Dict) -> None:
    from core.tools.neo4j_ops import get_neo4j_driver
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            t = f.get("triage") if isinstance(f.get("triage"), dict) else {}
            s.run("MATCH (x:SecurityFinding {id: $id}) SET x.status = $st, x.severity = $sev, "
                  "x.fix_card = $card, x.closed_at = $closed, x.note = $note, "
                  "x.triage_verdict = $tv, x.triage = $triage",
                  id=f["id"], st=f.get("status"), sev=f.get("severity"), card=f.get("fix_card"),
                  closed=f.get("closed_at"), note=f.get("note"), tv=t.get("verdict"),
                  triage=json.dumps(t, ensure_ascii=False) if t else None)
    finally:
        d.close()


def store_finding(f: Dict) -> str:
    with open(findings_path(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(f, ensure_ascii=False, default=str) + "\n")
    try:
        _pg_upsert(f)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ finding {f['id']}: Grafana copy failed: {str(e)[:160]}")
    try:  # the graph copy is best-effort and loud
        from core.tools.neo4j_ops import get_neo4j_driver
        d = get_neo4j_driver()
        try:
            with d.session() as s:
                s.run("""MERGE (x:SecurityFinding {id: $id})
                         SET x.title = $title, x.severity = $severity, x.category = $category,
                             x.endpoint = $endpoint, x.status = $status, x.impact = $impact,
                             x.steps = $steps, x.found_at = $found_at, x.issue_key = $key,
                             x.fingerprint = $fp, x.attacker = $attacker,
                             x.missing_control = $missing, x.root_cause = $root,
                             x.gain = $gain, x.blast_radius = $blast
                         WITH x OPTIONAL MATCH (t:Ticket {id: $key})
                         FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END |
                                  MERGE (x)-[:FOUND_IN]->(t))""",
                      id=f["id"], title=f["title"], severity=f["severity"], category=f["category"],
                      endpoint=f["endpoint"], status=f["status"], impact=f["impact"],
                      steps=json.dumps(f["steps"], ensure_ascii=False), found_at=f["found_at"],
                      key=f["issue_key"], fp=f.get("fingerprint"), attacker=f.get("attacker"),
                      missing=f.get("missing_control"),
                      root=json.dumps(f["root_cause"], ensure_ascii=False) if f.get("root_cause") else None,
                      gain=f.get("gain"), blast=f.get("blast_radius"))
        finally:
            d.close()
        return "stored (log + KB)"
    except Exception as e:  # noqa: BLE001
        return f"stored in logs/security/findings.jsonl — ⚠️ KB copy failed: {str(e)[:120]}"


def load_findings() -> List[Dict]:
    p = findings_path()
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


# ── a fix card fixes what the replay shows ─────────────────────────────────────────────────────
# SEC-ONODE-66-1 (16-17 Nov 2026): the red team recorded a malformed Content-Length header being
# rejected by the HTTP parser before routing, leaking the framework's default body. The blue team's
# fix card (ONODE-68) was titled "unmatched routes leak the framework default 404 body"; the
# designer filed the header under "the card's evidence block is narration" (in `notes`) and designed
# for unmatched routes. Every example of that contract was already true on the deployed app. The
# chain went green end to end in nine minutes — design, 10 QA rows, code, gate 3, 385/385, card
# Done — and the replay was as OPEN as before. Nobody had asked whether the contract contains the
# request that shows the hole.
_OWN_HEADERS = {"x-request-id", "accept", "user-agent", "host", "connection", "accept-encoding"}


def open_fix_findings(card: str, findings: Optional[List[Dict]] = None) -> List[Dict]:
    """The findings `card` is the fix card of and that are not closed or dismissed."""
    key = str(card or "").strip().upper()
    rows = load_findings() if findings is None else findings
    return [f for f in rows if key and str(f.get("fix_card") or "").upper() == key
            and f.get("status") not in ("closed", "false_positive")]


def evidence_inputs(finding: Dict) -> List[Dict]:
    """What each EVIDENCE request of a finding sends that an ordinary request does not: its header
    names and query-parameter names. [{"n": 1, "request": "GET /nope", "headers": [...], "query": [...]}]"""
    out = []
    n = 0
    for st in normalize_steps(finding.get("steps") or []):
        req = st.get("request") if isinstance(st, dict) else None
        if not isinstance(req, dict):
            continue
        n += 1
        if st.get("setup"):
            continue
        path = str(req.get("path") or "")
        query = sorted({kv.split("=", 1)[0] for kv in path.split("?", 1)[1].split("&") if kv}) if "?" in path else []
        headers = sorted({str(h).lower() for h in (req.get("headers") or {}) if str(h).lower() not in _OWN_HEADERS})
        out.append({"n": n, "request": f"{str(req.get('method') or 'GET').upper()} {path.split('?', 1)[0]}",
                    "headers": headers, "query": query})
    return out


def fix_coverage_problems(finding: Dict, contract: Dict) -> List[str]:
    """Why a FIX card's contract does not address its finding ([] = it does). Every header name and
    query parameter an evidence request sends must be named by an OBLIGATION of the contract (a
    worked example, an error, an edge case or a business rule). `notes` do not count: a note is
    where narration goes, and the request that shows the hole is not narration."""
    if not isinstance(contract, dict) or not isinstance(finding, dict):
        return []
    from core.test_obligations import obligations
    text = "\n".join(o.text for o in obligations(contract)).lower()
    text += "\n" + json.dumps(contract.get("worked_examples") or [], ensure_ascii=False).lower()
    problems, seen = [], set()
    for ev in evidence_inputs(finding):
        for kind, names in (("header", ev["headers"]), ("query parameter", ev["query"])):
            for name in names:
                if (kind, name) in seen or name.lower() in text:
                    continue
                seen.add((kind, name))
                problems.append(
                    f"{finding.get('id')}: the request that shows the hole sends the {kind} `{name}` (replay step "
                    f"{ev['n']}: {ev['request']}), and no obligation of this contract mentions it — no worked "
                    f"example, error, edge case or business rule. This card exists to change what THAT request "
                    f"answers: state the wanted answer for it as an error_contract entry and a worked example "
                    f"(input carrying the {kind}). A `notes` line does not count — the replay's request is the "
                    f"card's subject, not narration.")
    return problems


def replay_brief(finding: Dict) -> str:
    """The finding's evidence requests in one block, for the fix card's designer."""
    lines = []
    for ev in evidence_inputs(finding):
        extra = "; ".join(x for x in (("headers: " + ", ".join(ev["headers"])) if ev["headers"] else "",
                                      ("query: " + ", ".join(ev["query"])) if ev["query"] else "") if x)
        lines.append(f"  {ev['n']}. {ev['request']}" + (f"  [{extra}]" if extra else ""))
    return "\n".join(lines)
