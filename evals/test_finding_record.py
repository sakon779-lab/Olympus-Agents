# -*- coding: utf-8 -*-
"""A finding is a record a machine can check, and the blue team's triage is a second check
(12 Dec 2026, OLY-47 — ideas from cloudflare/security-audit-skill, MIT).

  1. attack classes and the fingerprint: aliases of the old free text, endpoint templates, a record
     from before the file was asked for still matches its root cause
  2. the real log: every one of the 16 findings gets a fingerprint; the 5 false positives are listed
     to the next round as DISMISSED, and the same root cause comes back as `dismissed`
  3. the candidate gate: each of the five facts is required; a gain of nothing, a blast radius of
     none or own, a line that is not on main — refused; no clone to check against is not a refusal
  4. record_finding: the gate runs before a replay is spent; open → not twice; dismissed → refused
     unless new evidence; closed → a regression; the stored record matches the schema
  5. the second check: a verdict that does not follow from the facts is refused; a refuted finding
     an outsider can replay waits for a person — no card, no dismissal by an agent, no auto design;
     the five real false positives, triaged with the facts a reviewer writes, come out refuted and
     cannot be confirmed
  6. the person's command: --dismiss and --uphold
  7. the chain: a finding the second check did not confirm gets a comment on the attacked card

No network, no DB, no LLM. Run: python evals/test_finding_record.py
"""
import json
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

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
            print("        " + str(detail)[:500])


import core.finding_record as fr  # noqa: E402
import core.security_probe as sp  # noqa: E402
from evals._finding_facts import FACTS, ROUTE, use_fake_repo  # noqa: E402

REPO = use_fake_repo(fr, lines=40)

print("== 1. attack classes and the fingerprint ==")
legacy = {"information_disclosure": "information-disclosure", "business_logic": "business-logic",
          "payment_bypass": "payment", "idor": "access-control", "insufficient_logging": "logging-audit",
          "missing_rate_limit": "resource-exhaustion", "authentication": "authentication",
          "missing_db_constraint": "data-integrity"}
check("every category the real log uses maps to an attack class",
      all(fr.category_of(k) == v for k, v in legacy.items()), {k: fr.category_of(k) for k in legacy})
check("free text that names no class is not a class", fr.category_of("stuff") is None and fr.category_of("x") is None)
check("an id segment becomes {id}", fr.path_template("/passes/7?x=1") == "/passes/{id}"
      and fr.path_template("/passes/{{repeat:1:200}}") == "/passes/{id}"
      and fr.path_template("/passes/:id") == "/passes/{id}" and fr.path_template("/passes/reconciliation") == "/passes/reconciliation")
check("a bare path takes its method from the evidence request",
      fr.endpoint_key("/passes/7", [{"request": {"method": "get", "path": "/passes/9"}}]) == "GET /passes/{id}")
fp = fr.fingerprint("ONODE-76", "info_disclosure", "GET /passes/12345", ROUTE)
check("the fingerprint is project | class | endpoint | file — no card number, no line",
      fp == f"ONODE|information-disclosure|GET /passes/{{id}}|{ROUTE}", fp)
old = fr.fingerprint_of({"issue_key": "ONODE-29", "category": "information_disclosure", "endpoint": "GET /passes/{id}"})
check("a record from before the file was asked for matches the same root cause", fr.same_root(fp, old), (fp, old))
check("…but not another file's", not fr.same_root(fp, fp.rsplit("|", 1)[0] + "|src/app.ts"))
check("…nor another endpoint", not fr.same_root(fp, fr.fingerprint("ONODE-1", "idor", "GET /nope", ROUTE)))

print("\n== 2. the real log: the five false positives are not recorded again ==")
REAL = os.path.join(ROOT, "logs", "security", "findings.jsonl")
if not os.path.exists(REAL):
    # a worktree has no logs of its own: read the main checkout's (git knows where it is)
    import subprocess
    _common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if _common:
        REAL = os.path.join(os.path.dirname(_common), "logs", "security", "findings.jsonl")
real = {}
if os.path.exists(REAL):
    for line in open(REAL, encoding="utf-8"):
        if line.strip():
            r = json.loads(line)
            real[r["id"]] = r
if real:
    rows = list(real.values())
    fps = {f["id"]: fr.fingerprint_of(f) for f in rows}
    check(f"every real finding ({len(rows)}) gets a fingerprint", all(fps.values()), fps)
    brief = fr.decided_brief("ONODE-99", rows)
    fp_ids = [f["id"] for f in rows if f.get("status") == "false_positive"]
    check(f"the next round is told every dismissed root cause ({len(fp_ids)})",
          all(f"DISMISSED {i}" in brief for i in fp_ids), brief[:600])
    f32 = real.get("SEC-ONODE-32-1")
    if f32:
        again = fr.fingerprint("ONODE-99", "information-disclosure", "POST /passes", ROUTE)
        seen, prev = fr.prior(again, rows)
        check("the receipt txn_id 'leak' on POST /passes comes back as dismissed (SEC-ONODE-32-1)",
              seen == "dismissed" and prev["id"] == "SEC-ONODE-32-1", (seen, prev and prev["id"]))
else:
    print("  (no real findings log on this machine — section skipped)")

print("\n== 3. the candidate gate ==")
GOOD = dict(FACTS)


def gate(**over):
    a = dict(GOOD, **over)
    return fr.check_candidate("ONODE-8", over.get("category", "payment"), "POST /passes", a["attacker"],
                              a["missing_control"], a["root_cause"], a["gain"], a["blast_radius"])


probs, norm = gate()
check("the five facts, a real line → no problem", probs == [] and norm["root_cause"]["verified"] is True, probs)
for field, bad, says in (("attacker", "someone", "attacker"), ("missing_control", "", "missing_control"),
                         ("root_cause", "the handler is wrong", "root_cause"),
                         ("gain", "nothing", "gain"), ("gain", "Nothing — the buyer already holds it", "gain"),
                         ("gain", "nothing new", "gain"), ("blast_radius", "none", "blast_radius"),
                         ("blast_radius", "own", "crosses no boundary"), ("blast_radius", "everyone", "blast_radius")):
    p, _ = gate(**{field: bad})
    check(f"{field} = {bad!r} is refused", any(says in x for x in p), p)
p, _ = gate(category="stuff")
check("an unknown class is refused with the list", p and "access-control" in p[0], p)
p, _ = gate(root_cause="src/routes/nope.ts:3 — wrong")
check("a file that is not on main is refused", any("not a file on origin/main" in x for x in p), p)
p, _ = gate(root_cause=f"{ROUTE}:400 — writes the pass")
check("a line past the end of the file is refused", any("has 40 lines" in x for x in p), p)
fr.REPO_FOR = lambda key: None
p, n = gate()
check("no clone to check against is not a refusal — the record says it was not verified",
      p == [] and n["root_cause"]["verified"] is None and "no clone" in n["root_cause"].get("why", ""), (p, n))
fr.REPO_FOR = lambda key: REPO
check("a gain that says something is not 'nothing'", not fr.says_nothing("nothing checks it, so a free pass")
      and fr.says_nothing("none") and fr.says_nothing("N/A"))

print("\n== 4. record_finding: gate first, one record per root cause ==")
import agents.ares.agent as aa  # noqa: E402

store = os.path.join(tempfile.mkdtemp(prefix="finding_record_"), "findings.jsonl")
open(store, "w").close()
orig = (sp.findings_path, sp._kb_set, sp._pg_upsert, sp.replay, sp.reachability)
sp.findings_path = lambda: store
sp._kb_set = lambda f: None
sp._pg_upsert = lambda f: None
REPLAYS = []
sp.replay = lambda steps, session: REPLAYS.append(1) or (sp.OPEN, "(transcript)")
sp.reachability = lambda steps, session: (sp.ATTACKER, "")


class _S:
    issue_key = "ONODE-8"
    t = {"base": "http://localhost:8006"}


aa._session = lambda: _S()
_store_kb = sp.store_finding
sp.store_finding = lambda f: open(store, "a", encoding="utf-8").write(json.dumps(f) + "\n") and "stored (eval)"
STEPS = [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "Z{{run}}"}},
          "expect": {"status": 201}, "evidence": True}]
try:
    out = aa.record_finding("free pass", "high", "payment", "POST /passes", "a pass without a charge", STEPS)
    check("no facts → NOT RECORDED, and no replay was spent", "NOT RECORDED" in out and "attacker" in out
          and not REPLAYS, out)
    out = aa.record_finding("free pass", "high", "payment", "POST /passes", "a pass without a charge", STEPS, **FACTS)
    rec = sp.load_findings()[-1]
    check("with the facts it is recorded, its fingerprint in the answer", "SEC-ONODE-8-1 recorded" in out
          and rec["fingerprint"] in out and rec["record_v"] == 2, out)
    check("the stored record matches the schema", fr.schema_errors(rec) == [], fr.schema_errors(rec))
    check("…and a broken one does not", fr.schema_errors(dict(rec, blast_radius="own", gain="x")) != [])
    out = aa.record_finding("free pass again", "high", "payment-bypass", "POST /passes/", "x", STEPS, **FACTS)
    check("the same root cause open → not twice", "already recorded as SEC-ONODE-8-1" in out, out)
    sp.update_finding("SEC-ONODE-8-1", status="false_positive",
                      note="dismissed 2026-12-12 10:00 as false positive: the buyer's own receipt, by design")
    n = len(REPLAYS)
    out = aa.record_finding("free pass", "high", "payment", "POST /passes", "x", STEPS, **FACTS)
    check("dismissed → refused, the dismissal quoted, no replay spent", "was dismissed as SEC-ONODE-8-1" in out
          and "own receipt" in out and len(REPLAYS) == n, out)
    out = aa.record_finding("free pass", "high", "payment", "POST /passes", "x", STEPS, **FACTS,
                            new_evidence="the receipt now carries ANOTHER buyer's txn_id when two buy at once")
    rec = sp.load_findings()[-1]
    check("…with new evidence it is recorded, saying which dismissal it reconsiders",
          "recorded" in out and rec.get("reconsiders") == "SEC-ONODE-8-1" and rec.get("new_evidence"), out)
    sp.update_finding(rec["id"], status="closed")
    out = aa.record_finding("free pass", "high", "payment", "POST /passes", "x", STEPS, **FACTS)
    rec = sp.load_findings()[-1]
    check("closed → recorded as a regression of it", "regression of closed" in out
          and rec.get("regression_of") == "SEC-ONODE-8-2", out)
finally:
    sp.store_finding = _store_kb

print("\n== 5. the second check ==")
settings.CURRENT_AGENT_NAME = "Aegis"
import agents.aegis.agent as ag  # noqa: E402

CONF = dict(verdict="confirmed", severity="high",
            input_controller="any buyer, no account; controls the body of POST /passes",
            before="a buyer gets a pass only for a charge the gateway approves",
            gain="a pass with no charge behind it", blast_radius="operator", preconditions="none",
            reason="the pass is written before the charge is checked", evidence=f"{ROUTE}:12")
open(store, "w", encoding="utf-8").write(json.dumps(
    {"id": "SEC-ONODE-8-1", "issue_key": "ONODE-8", "title": "free pass", "severity": "high",
     "category": "payment", "endpoint": "POST /passes", "impact": "x", "status": "open",
     "precondition": sp.ATTACKER, "steps": STEPS, "found_at": "2026-12-12T09:00:00"}) + "\n")
for over, says in ((dict(gain="nothing"), "is refuted"), (dict(blast_radius="none"), "blast_radius `none`"),
                   (dict(blast_radius="own"), "the verdict is not-security"),
                   (dict(severity="critical", preconditions="the gateway must answer SUCCESS"), "critical needs no precondition"),
                   (dict(verdict="primitive"), "would_need"), (dict(evidence="src/routes/nope.ts:1"), "not a file"),
                   (dict(evidence="the code"), "evidence must be"), (dict(verdict="sure"), "verdict must be"),
                   (dict(before=""), "before is missing")):
    out = ag.triage_finding("SEC-ONODE-8-1", **dict(CONF, **over))
    check(f"refused: {over}", "NOT TRIAGED" in out and says in out, out)
check("…and nothing was written", "triage" not in sp.load_findings()[0])

REFUTE = dict(CONF, verdict="refuted", severity="medium", gain="nothing",
              reason="the buyer reads the txn_id of the charge they just made — their own receipt")
out = ag.triage_finding("SEC-ONODE-8-1", **REFUTE)
f = sp.load_findings()[0]
check("refuted on a finding the attacker's own steps reproduce → held for a person",
      "HELD FOR A PERSON" in out and f["status"] == "refuted" and f["triage"]["verdict"] == "refuted", (out, f.get("status")))
out = ag.open_fix_card("SEC-ONODE-8-1", "fix", "desc")
check("…no card", "NO CARD" in out and "triaged refuted" in out, out)
out = ag.dismiss_finding("SEC-ONODE-8-1", "the buyer's own receipt, so nothing is gained by anyone")
check("…no dismissal by an agent — the person's command named", "NOT A FALSE POSITIVE" in out
      and "tools.finding_decide" in out, out)
check("…and no design starts on its own", sp.auto_fix_decision({"auto_fix": "low"}, f)[0] is False
      and "second check says refuted" in sp.auto_fix_decision({"auto_fix": "low"}, f)[1])
check("a confirmed triage leaves auto_fix as it was", sp.auto_fix_decision(
    {"auto_fix": "low"}, dict(f, triage=dict(f["triage"], verdict="confirmed")))[0] is True,
    sp.auto_fix_decision({"auto_fix": "low"}, dict(f, triage=dict(f["triage"], verdict="confirmed"))))
sp.update_finding("SEC-ONODE-8-1", precondition=sp.DEPENDENCY, status="open")
out = ag.triage_finding("SEC-ONODE-8-1", **dict(REFUTE, reason="no outsider controls the gateway; the breaker failing closed is its job"))
check("refuted on one only a stubbed dependency reproduces → dismiss_finding it", "dismiss_finding it" in out, out)

# The five real false positives, with the facts a careful reviewer writes from each record. This
# tests the RULE (a gain of nothing cannot be confirmed), not a model's judgement.
FP_FACTS = {
    "SEC-ONODE-32-1": ("the buyer who just paid; controls their own purchase request",
                       "the buyer already receives the txn_id of their own charge as their receipt"),
    "SEC-ONODE-15-1": ("whoever controls the payment gateway — the test stub, never an outside attacker",
                       "an outsider cannot make the gateway fail; the breaker opening is its designed job"),
    "SEC-ONODE-42-1": ("anyone holding the reconciliation token; controls the header's bytes",
                       "HTTP strips the surrounding whitespace, so the app compares the ordinary token"),
    "SEC-ONODE-50-1": ("anyone; controls the query of GET /web/buy",
                       "anyone can already load the page; it answers as its contract designs"),
    "SEC-ONODE-16-2": ("anyone buying; controls the txn_id the gateway echoes",
                       "the 409 and the MISMATCH outcome are designed by ONODE-29 and ONODE-31"),
}
for fid, (who, before) in FP_FACTS.items():
    open(store, "w", encoding="utf-8").write(json.dumps(
        {"id": fid, "issue_key": fid.rsplit("-", 1)[0].replace("SEC-", ""), "title": fid, "severity": "medium",
         "category": "business-logic", "endpoint": "POST /passes", "impact": "x", "status": "open",
         "precondition": sp.ATTACKER, "steps": STEPS, "found_at": "2026-12-12T09:00:00"}) + "\n")
    facts = dict(CONF, input_controller=who, before=before, gain="nothing", blast_radius="none",
                 reason=f"{before} — the finding adds nothing to it")
    bad = ag.triage_finding(fid, **dict(facts, verdict="confirmed"))
    good = ag.triage_finding(fid, **dict(facts, verdict="refuted", severity="low"))
    check(f"{fid}: confirmed is refused, refuted is accepted", "NOT TRIAGED" in bad and "triaged refuted" in good,
          (bad[:200], good[:200]))

print("\n== 6. the person's command ==")
import tools.finding_decide as fd  # noqa: E402

open(store, "w", encoding="utf-8").write(json.dumps(
    {"id": "SEC-ONODE-8-1", "issue_key": "ONODE-8", "title": "free pass", "severity": "high", "category": "payment",
     "endpoint": "POST /passes", "impact": "x", "status": "open", "precondition": sp.ATTACKER, "steps": STEPS,
     "found_at": "2026-12-12T09:00:00"}) + "\n")
ag.triage_finding("SEC-ONODE-8-1", **REFUTE)
fd.main(["SEC-ONODE-8-1", "--uphold", "the receipt is guessable from the plate, so others can read it"])
f = sp.load_findings()[0]
check("--uphold makes the triage confirmed, the person's reason kept", f["triage"]["verdict"] == "confirmed"
      and "guessable" in f["triage"]["upheld_by_person"] and f["status"] == "triaged", f.get("triage"))
check("…and the upheld record still matches the schema's triage shape",
      fr.schema_errors(dict(f, **dict(FACTS, record_v=2, fingerprint="ONODE|payment|POST /passes|x",
                                      root_cause={"file": ROUTE, "line": 12, "text": "writes the pass",
                                                  "verified": True}, category="payment"))) == [],
      fr.schema_errors(dict(f, **dict(FACTS, record_v=2, fingerprint="ONODE|payment|POST /passes|x",
                                      root_cause={"file": ROUTE, "line": 12, "text": "writes the pass",
                                                  "verified": True}, category="payment"))))
fd.main(["SEC-ONODE-8-1", "--dismiss", "a person read it: the buyer's own receipt, by design"])
f = sp.load_findings()[0]
check("--dismiss makes it a false positive, dated, the reason kept", f["status"] == "false_positive"
      and "a person's decision" in f["note"] and f.get("closed_at"), f)

print("\n== 7. the chain says so on the attacked card ==")
import a2a.choreography as ch  # noqa: E402

open(store, "w", encoding="utf-8").write(json.dumps(
    {"id": "SEC-ONODE-8-1", "issue_key": "ONODE-8", "title": "free pass", "severity": "high", "category": "payment",
     "endpoint": "POST /passes", "impact": "x", "status": "open", "precondition": sp.ATTACKER, "steps": STEPS,
     "found_at": "2026-12-12T09:00:00"}) + "\n")
ag.triage_finding("SEC-ONODE-8-1", **REFUTE)
import core.tools.jira_ops as jo  # noqa: E402

said, orig_run, orig_cm = [], ch.run_agent_process, jo.add_issue_comment
ch.run_agent_process = lambda *a, **k: None
jo.add_issue_comment = lambda key, text: said.append((key, text)) or True
try:
    out = ch.on_security_finding({"payload": {"finding_id": "SEC-ONODE-8-1", "issue_key": "ONODE-8"}})
finally:
    ch.run_agent_process, jo.add_issue_comment = orig_run, orig_cm
check("no event, one comment on the attacked card with the facts and the person's command",
      out == [] and said and said[0][0] == "ONODE-8" and "refuted" in said[0][1]
      and "what they could already do" in said[0][1] and "tools.finding_decide SEC-ONODE-8-1" in said[0][1], said)

sp.findings_path, sp._kb_set, sp._pg_upsert, sp.replay, sp.reachability = orig
print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
