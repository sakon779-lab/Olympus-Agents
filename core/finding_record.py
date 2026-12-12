"""A security finding as a record a machine can check, and the second check that judges it.

12 Dec 2026, OLY-47 (ideas taken from outside: cloudflare/security-audit-skill, MIT licence — its
candidate gate, its stable fingerprint, and the five facts its second reviewer writes before a
verdict). Ares had recorded 16 findings; 5 were false positives, and every one of the five gave an
outside attacker nothing they did not already have:
  SEC-ONODE-32-1  the buyer read the txn_id of the charge they had just made — their own receipt
  SEC-ONODE-15-1  the breaker opened because Ares armed the gateway to fail; no outsider can
  SEC-ONODE-42-1  HTTP strips the whitespace the "attack" added; the app saw the ordinary token
  SEC-ONODE-50-1  a calibration probe of a page answering as designed
  SEC-ONODE-16-2  a 409 and an outcome later cards had designed
Each was caught afterwards, by a person or by a guardrail written for that one shape. What the
record lacked was the question that catches all five: what does this add to what the attacker
could already do, and whose data or money does it reach?

So a finding now names (security.finding_names_boundary):
  attacker         who sends it and what they control
  missing_control  the check that is absent or wrong
  root_cause       `file:line — why`, the line read on the project's origin/main
  gain             what the attack adds to what that party could already do — never "nothing"
  blast_radius     other-tenants | other-users | operator — never none, never only the attacker's own
  category         one attack class of CATEGORIES (aliases of the old free text are accepted)
and carries a fingerprint the code derives — project | class | endpoint template | root-cause file —
so the same root cause is recognised in every run (security.finding_fingerprint): open → not
recorded twice; dismissed → not recorded again without new evidence; closed → a regression of it.

Aegis's triage is the second check (security.triage_facts): five facts before the verdict —
input_controller, before, gain, blast_radius, preconditions — then one verdict of VERDICTS, and the
verdict must follow from the facts. A fix card opens only on `confirmed`.

The schema of a stored record is core/schemas/security_finding.schema.json;
`python -m core.finding_record --check` validates every record in the log against it.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from typing import Dict, List, Optional, Tuple

RECORD_V = 2

# The attack classes a finding is filed under. Taken from the ordinary classes of the Cloudflare
# skill's ATTACK-CLASSES.md, cut to what a deployed HTTP service on our QA stacks can show.
CATEGORIES = {
    "access-control": "reading or changing another party's object, or a function above one's role "
                      "(IDOR/BOLA, a missing or wrong authorization check)",
    "authentication": "acting without proving who you are, or as someone else (token, key, session checks)",
    "injection": "input reaching a query, command, template, path or page as code",
    "business-logic": "an outcome the rules forbid: a price, a state or a step the design does not allow",
    "payment": "value without the matching charge, or a charge without the matching value",
    "mass-assignment": "a field the server should compute, accepted from the request",
    "idempotency-race": "one action counted twice: repeats, parallel requests, replays",
    "information-disclosure": "data or internals a caller should not see: others' data, stack traces, "
                              "framework errors",
    "resource-exhaustion": "one caller using up shared capacity: a missing or bypassable rate limit, unbounded work",
    "logging-audit": "an action the audit trail misses or records wrongly",
    "data-integrity": "stored state that can become wrong: a missing constraint, an inconsistent write",
}
_ALIASES = {
    "idor": "access-control", "bola": "access-control", "authorization": "access-control",
    "authz": "access-control", "broken-access-control": "access-control",
    "authn": "authentication", "auth": "authentication",
    "sqli": "injection", "sql-injection": "injection", "xss": "injection", "ssti": "injection",
    "path-traversal": "injection", "command-injection": "injection",
    "biz": "business-logic", "logic": "business-logic",
    "payment-bypass": "payment",
    "idempotency": "idempotency-race", "race": "idempotency-race", "race-condition": "idempotency-race",
    "double-spend": "idempotency-race", "replay": "idempotency-race",
    "info-disclosure": "information-disclosure", "information-leak": "information-disclosure",
    "info-leak": "information-disclosure", "data-exposure": "information-disclosure",
    "missing-rate-limit": "resource-exhaustion", "rate-limit": "resource-exhaustion", "dos": "resource-exhaustion",
    "denial-of-service": "resource-exhaustion",
    "insufficient-logging": "logging-audit", "logging": "logging-audit", "audit": "logging-audit",
    "missing-db-constraint": "data-integrity", "integrity": "data-integrity",
}
BLAST = ("other-tenants", "other-users", "operator", "own", "none")
REACHES_OTHERS = ("other-tenants", "other-users", "operator")
VERDICTS = ("confirmed", "primitive", "refuted", "not-security", "unclear")

# Adapted from the severity anchors of cloudflare/security-audit-skill (MIT).
SEVERITY_SCALE = """\
- critical — anyone, with no account, gains code execution, the whole data store, any account, or
  value without paying, at will.
- high — an explicit control is fully defeated with real consequences: authentication bypassed,
  other users' data read or changed, value obtained without its charge, the shared service stopped
  by one unauthenticated caller.
- medium — a real boundary violation with a limited blast radius, uncommon preconditions, or a
  narrow set of resources.
- low — non-secret internals disclosed, or an effect that takes sustained effort for little gain.
- info — real but minimal; useful only as a step toward something larger.
The high/medium test: does the result FULLY defeat a control for an action with real consequences,
or only weaken it? If you cannot state the damage concretely, the severity is lower than it feels."""

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schemas", "security_finding.schema.json")


# ── attack class, endpoint, fingerprint ───────────────────────────────────────────────────────
def _norm_word(s) -> str:
    return re.sub(r"[\s_]+", "-", str(s or "").strip().lower())


def category_of(raw) -> Optional[str]:
    """The attack class a free-text category names, or None."""
    w = _norm_word(raw)
    if w in CATEGORIES:
        return w
    return _ALIASES.get(w)


def categories_text() -> str:
    return "\n".join(f"  {k} — {v}" for k, v in CATEGORIES.items())


_ID_SEG = re.compile(r"\d+|[0-9a-fA-F-]{16,}|.{25,}")


def path_template(path: str) -> str:
    """/passes/7?x=1 → /passes/{id}. A segment that is a number, a long hex/uuid, longer than 24
    characters, a {{token}} or already a placeholder becomes {id}; a trailing slash is dropped."""
    p = str(path or "").split("?", 1)[0].split("#", 1)[0].strip() or "/"
    out = []
    for seg in p.split("/"):
        if not seg:
            out.append(seg)
        elif "{{" in seg or seg.startswith(":") or (seg.startswith("{") and seg.endswith("}")) \
                or _ID_SEG.fullmatch(seg):
            out.append("{id}")
        else:
            out.append(seg)
    t = "/".join(out).rstrip("/")          # /passes/ and /passes are one route
    return t if t.startswith("/") else "/" + t


def endpoint_key(endpoint: str, steps=None) -> str:
    """'GET /passes/{id}' from what the model wrote ('get /passes/7', '/passes/7'); the method of a
    bare path comes from the first evidence request to it, else ANY."""
    e = str(endpoint or "").strip()
    m = re.match(r"([A-Za-z]+)\s+(\S+)", e)
    if m:
        return f"{m.group(1).upper()} {path_template(m.group(2))}"
    tmpl = path_template(e)
    for st in steps or []:
        req = st.get("request") if isinstance(st, dict) else None
        if isinstance(req, dict) and not st.get("setup") and path_template(req.get("path")) == tmpl:
            return f"{str(req.get('method') or 'GET').upper()} {tmpl}"
    return f"ANY {tmpl}"


def fingerprint(issue_key: str, category: str, endpoint: str, root_file: str = "", steps=None) -> str:
    project = str(issue_key or "").split("-", 1)[0].upper()
    return "|".join((project, category_of(category) or _norm_word(category), endpoint_key(endpoint, steps),
                     str(root_file or "").strip().lstrip("/")))


def fingerprint_of(f: Dict) -> str:
    """A stored finding's fingerprint; a record from before 12 Dec 2026 gets one without a file."""
    if f.get("fingerprint"):
        return f["fingerprint"]
    return fingerprint(f.get("issue_key"), f.get("category"), f.get("endpoint"), "", f.get("steps"))


def _core(fp: str) -> str:
    return "|".join(str(fp).split("|")[:3])


def same_root(a: str, b: str) -> bool:
    """Same root cause: identical, or the same project/class/endpoint where one side names no file
    (a record from before the file was asked for)."""
    if a == b:
        return True
    fa, fb = str(a).split("|")[3:4], str(b).split("|")[3:4]
    return _core(a) == _core(b) and (not (fa and fa[0]) or not (fb and fb[0]))


_OPEN = ("open", "triaged", "fixing", "refuted")


def prior(fp: str, findings: List[Dict]) -> Tuple[Optional[str], Optional[Dict]]:
    """('open'|'dismissed'|'closed', the finding) for the newest finding with the same root cause."""
    for f in reversed(findings):
        if not same_root(fp, fingerprint_of(f)):
            continue
        st = f.get("status")
        if st in _OPEN:
            return "open", f
        if st == "false_positive":
            return "dismissed", f
        if st == "closed":
            return "closed", f
    return None, None


def decided_brief(issue_key: str, findings: List[Dict], limit: int = 20) -> str:
    """What the red team must not record again for this project: root causes being fixed and root
    causes a person or the blue team dismissed, each with why. (Cloudflare's skill gives a reviewer
    the known findings for the same reason: a rejected claim is kept so no run repeats it.)"""
    project = str(issue_key or "").split("-", 1)[0].upper()
    rows = [f for f in findings if str(f.get("issue_key", "")).split("-", 1)[0].upper() == project
            and f.get("status") in _OPEN + ("false_positive",)]
    if not rows:
        return ""
    lines = ["## Already decided in this project — do not record these root causes again"]
    for f in rows[-limit:]:
        if f.get("status") == "false_positive":
            why = re.sub(r"^dismissed \S+ \S+ as false positive:\s*", "", str(f.get("note") or ""))
            lines.append(f"- DISMISSED {f['id']} [{fingerprint_of(f)}] {str(f.get('title'))[:90]} — {why[:160]}")
        else:
            lines.append(f"- BEING FIXED {f['id']} [{fingerprint_of(f)}] {str(f.get('title'))[:90]}")
    return "\n".join(lines)


# ── where in the code ─────────────────────────────────────────────────────────────────────────
_LOC = re.compile(r"^\s*`?([A-Za-z0-9_.@\[\]()+\-/]+\.[A-Za-z0-9]+):(\d+)(?:-(\d+))?`?\s*[—–:\-]*\s*(.*)$", re.S)
_CITE = re.compile(r"^\s*([A-Z][A-Z0-9]*-\d+)\s*[ :#]\s*([WEXB]\d+)\b")

REPO_FOR = None            # eval hook: key -> repo path with an origin/main ref
_REFRESHED = set()


def parse_location(text) -> Optional[Dict]:
    m = _LOC.match(str(text or ""))
    if not m:
        return None
    out = {"file": m.group(1).lstrip("/"), "line": int(m.group(2)), "text": m.group(4).strip()}
    if m.group(3):
        out["end"] = int(m.group(3))
    return out


def _repo(issue_key: str) -> Optional[str]:
    if REPO_FOR is not None:
        return REPO_FOR(issue_key)
    try:
        from a2a.choreography import _codesync_target
        t = _codesync_target(issue_key)
        return t[0] if t else None
    except Exception:  # noqa: BLE001 — no repo is "cannot check", never a pass or a refusal
        return None


def _show(repo: str, path: str):
    return subprocess.run(["git", "-C", repo, "show", f"origin/main:{path}"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60)


def verify_location(issue_key: str, file: str, line: int) -> Tuple[Optional[bool], str]:
    """(True, '') the line exists on the project's origin/main · (False, why) it does not ·
    (None, why) nothing to check it against (no registered repo, no clone) — never a refusal."""
    repo = _repo(issue_key)
    if not repo or not os.path.isdir(os.path.join(repo, ".git")):
        return None, f"no clone of {str(issue_key).split('-')[0]}'s repo to check it against"
    r = _show(repo, file)
    if r.returncode != 0 and repo not in _REFRESHED and REPO_FOR is None:
        _REFRESHED.add(repo)
        try:
            from a2a.choreography import _refresh_clone
            _refresh_clone(repo, issue_key)
            r = _show(repo, file)
        except Exception:  # noqa: BLE001
            pass
    if r.returncode != 0:
        return False, f"{file} is not a file on origin/main"
    n = len(r.stdout.splitlines())
    if not 1 <= int(line) <= n:
        return False, f"{file} has {n} lines on origin/main — line {line} is not one of them"
    return True, ""


def verify_citation(text: str, issue_key: str) -> Tuple[Optional[bool], str]:
    """Evidence for a verdict: `file:line` on main, or `<KEY> <id>` — an obligation of that card's
    contract (E3, B7 …). (True|False|None, why) like verify_location."""
    loc = parse_location(text)
    if loc:
        return verify_location(issue_key, loc["file"], loc["line"])
    m = _CITE.match(str(text or ""))
    if m:
        try:
            from core.contract_store import contract_from_git
            from core.test_obligations import obligations
            c = contract_from_git(m.group(1))
        except Exception as e:  # noqa: BLE001
            return None, f"could not read {m.group(1)}'s contract: {str(e)[:80]}"
        if not c:
            return False, f"{m.group(1)} has no design contract"
        if m.group(2) not in {o.id for o in obligations(c)}:
            return False, f"{m.group(1)}'s contract has no obligation {m.group(2)}"
        return True, ""
    return False, "evidence must be `path/to/file.ts:LINE` (the code that decides) or `<CARD> <ID>` (e.g. ONODE-29 E12)"


def read_project_source(issue_key: str, path: str = "") -> str:
    """A file of the project's origin/main (no path = the list of its files), read through Apollo's
    own clone, never an agent's workspace."""
    repo = _repo(issue_key)
    if not repo:
        return f"[ERROR] {issue_key}: the project registers no repo"
    if REPO_FOR is None and (not os.path.isdir(os.path.join(repo, ".git")) or not path):
        from a2a.choreography import _refresh_clone
        _refresh_clone(repo, issue_key)
    git = ["git", "-C", repo]
    if not path:
        out = subprocess.run(git + ["ls-tree", "-r", "--name-only", "origin/main"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=60).stdout
        files = [x for x in out.splitlines() if not x.startswith(("node_modules/", ".git"))]
        return "[SUCCESS] files on main:\n" + "\n".join(files[:300])
    r = _show(repo, path.lstrip("/"))
    if r.returncode != 0:
        return f"[ERROR] {path}: {r.stderr.strip()[:200]} — call read_source with no path to list files"
    numbered = "\n".join(f"{i:>5}  {l}" for i, l in enumerate(r.stdout.splitlines(), 1))
    return f"[SUCCESS] {path} (origin/main, line numbers on the left)\n{numbered[:14000]}"


# ── the candidate gate (Ares) ─────────────────────────────────────────────────────────────────
_NOTHING = re.compile(r"^\W*(nothing(?: new| more| beyond \S.*| it did not already have.*)?|none|no gain|n/?a|nil"
                      r"|ไม่มี|ไม่ได้อะไร)\W*(\s*[—–:.(\-].*)?$", re.I | re.S)


def says_nothing(text) -> bool:
    return not str(text or "").strip() or bool(_NOTHING.match(str(text).strip()))


def check_candidate(issue_key: str, category, endpoint, attacker, missing_control, root_cause, gain,
                    blast_radius, steps=None) -> Tuple[List[str], Dict]:
    """(problems, normalised fields). No problems = the finding names a boundary and a result."""
    problems, norm = [], {}
    cat = category_of(category)
    if not cat:
        problems.append(f"category `{category}` is not an attack class — use one of:\n{categories_text()}")
    norm["category"] = cat or _norm_word(category)
    if len(str(attacker or "").strip()) < 15:
        problems.append("attacker: say WHO sends it and WHAT they control — e.g. \"anyone on the internet, no "
                        "account; controls the path and the body of POST /passes\"")
    if len(str(missing_control or "").strip()) < 15:
        problems.append("missing_control: name the check that is absent or wrong — e.g. \"nothing checks that the "
                        "gateway's txn_id is non-empty before the pass is written\"")
    loc = parse_location(root_cause)
    if not loc:
        problems.append("root_cause: `path/to/file.ts:LINE — why` (read the code with read_source; the line is the "
                        "one that should refuse this and does not)")
    else:
        if len(loc["text"]) < 10:
            problems.append("root_cause: after `file:line`, say in a sentence what that line does wrong")
        ok, why = verify_location(issue_key, loc["file"], loc["line"])
        if ok is False:
            problems.append(f"root_cause: {why} — read the file with read_source and cite the line you read")
        loc["verified"] = ok
        if why:
            loc["why"] = why
        norm["root_cause"] = loc
    if says_nothing(gain) or len(str(gain).strip()) < 10:
        problems.append("gain: what does this add to what the attacker could ALREADY do by a path the design "
                        "gives them? If it adds nothing it is not a finding (SEC-ONODE-32-1: the buyer read the "
                        "txn_id of their own charge — their receipt).")
    br = _norm_word(blast_radius)
    if br not in BLAST:
        problems.append(f"blast_radius must be one of {', '.join(REACHES_OTHERS)}")
    elif br not in REACHES_OTHERS:
        problems.append(f"blast_radius `{br}`: a result that reaches nobody but the attacker crosses no boundary. "
                        f"If other users, other tenants or the operator (the business: its money, its internals, "
                        f"its service) lose something, say which.")
    norm["blast_radius"] = br
    norm["fingerprint"] = fingerprint(issue_key, norm["category"], endpoint,
                                      (norm.get("root_cause") or {}).get("file", ""), steps)
    return problems, norm


# ── the second check (Aegis) ──────────────────────────────────────────────────────────────────
def triage_problems(f: Dict, verdict, severity, input_controller, before, gain, blast_radius, preconditions,
                    reason, evidence, would_need=None, would_give=None) -> Tuple[List[str], Dict]:
    """(problems, the triage record). The verdict must follow from the facts written before it."""
    from core.security_probe import SEVERITIES
    problems = []
    v, sev, br = _norm_word(verdict), str(severity or "").strip().lower(), _norm_word(blast_radius)
    if v not in VERDICTS:
        problems.append(f"verdict must be one of {', '.join(VERDICTS)}")
    if sev not in SEVERITIES:
        problems.append(f"severity must be one of {SEVERITIES} (for refuted / not-security: what it would be if true)")
    for name, val, n in (("input_controller", input_controller, 10), ("before", before, 10),
                         ("preconditions", preconditions, 4), ("reason", reason, 20)):
        if len(str(val or "").strip()) < n:
            problems.append(f"{name} is missing or too short to check")
    if not str(gain or "").strip():
        problems.append("gain is missing — write `nothing` when the finding adds nothing to `before`")
    if br not in BLAST:
        problems.append(f"blast_radius must be one of {', '.join(BLAST)}")
    nothing = says_nothing(gain)
    if v in ("confirmed", "primitive") and nothing:
        problems.append(f"gain is `nothing` but the verdict is {v}: a finding that adds nothing to what the party "
                        f"could already do is refuted")
    if v == "confirmed":
        # The same rule as Ares's gate: a hole reaches someone other than the attacker. Live, 12 Dec:
        # with "`own` caps at low" Aegis kept `own` for SEC-ONODE-8-1 (a pass with no proof of payment —
        # the operator's books) and lowered the severity instead of asking whom it reaches.
        if br in ("none", "own"):
            problems.append(f"a confirmed hole reaches someone other than the attacker — blast_radius `{br}` says "
                            f"it does not. Ask again whom it reaches: other users, other tenants, or the operator "
                            f"(the business's money, records, reconciliation, service). If it truly lands only on "
                            f"the attacker's own data, the verdict is not-security")
        if sev == "critical" and not says_nothing(preconditions):
            problems.append("critical needs no precondition — anyone, at will. With a precondition it is high at most")
    if v == "primitive" and (len(str(would_need or "").strip()) < 10 or len(str(would_give or "").strip()) < 10):
        problems.append("a primitive names would_need (the other defect or condition an attack needs) and "
                        "would_give (what the attacker gets with it)")
    ev_ok, ev_why = (None, "")
    if v in ("confirmed", "refuted", "not-security", "primitive"):
        ev_ok, ev_why = verify_citation(evidence, f.get("issue_key"))
        if ev_ok is False:
            problems.append(f"evidence: {ev_why}")
    elif len(str(evidence or "").strip()) < 10:
        problems.append("evidence: for unclear, name the step that decides and why it cannot be read")
    record = {"verdict": v, "severity": sev, "input_controller": str(input_controller or "").strip(),
              "before": str(before or "").strip(), "gain": str(gain or "").strip(), "blast_radius": br,
              "preconditions": str(preconditions or "").strip(), "reason": str(reason or "").strip(),
              "evidence": str(evidence or "").strip(), "evidence_verified": ev_ok,
              "at": datetime.now().isoformat(timespec="seconds"), "by": "Aegis"}
    if ev_why:
        record["evidence_why"] = ev_why
    if v == "primitive":
        record.update(would_need=str(would_need or "").strip(), would_give=str(would_give or "").strip())
    return problems, record


def triage_verdict(f: Dict) -> Optional[str]:
    t = (f or {}).get("triage")
    return t.get("verdict") if isinstance(t, dict) else None


# ── the schema ────────────────────────────────────────────────────────────────────────────────
def schema() -> Dict:
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def schema_errors(f: Dict) -> List[str]:
    """Why a v2 record does not match the schema ([] = it does). A record before v2 is not judged."""
    if (f or {}).get("record_v") != RECORD_V:
        return []
    import jsonschema
    v = jsonschema.Draft202012Validator(schema())
    return [f"{'/'.join(map(str, e.path)) or '(record)'}: {e.message}" for e in v.iter_errors(f)][:20]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] != ["--check"]:
        print("usage: python -m core.finding_record --check   — validate every v2 finding in the log")
        return 2
    from core.security_probe import load_findings
    rows = load_findings()
    bad = 0
    for f in rows:
        errs = schema_errors(f)
        if errs:
            bad += 1
            print(f"✗ {f.get('id')}: " + "; ".join(errs))
    v2 = sum(1 for f in rows if f.get("record_v") == RECORD_V)
    print(f"{len(rows)} finding(s), {v2} structured (v{RECORD_V}), {bad} not matching the schema")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
