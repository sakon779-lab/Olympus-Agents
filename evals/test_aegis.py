# -*- coding: utf-8 -*-
"""Aegis, the blue team — one fix card per finding, and nothing closes without a CLOSED replay.

  1. close_finding: OPEN and INCONCLUSIVE replays are refused; a CLOSED one closes, with a date
  2. open_fix_card: one per finding; the card carries the red team's steps and the replay as its
     done-when; the finding moves to "fixing" with the card's key
  3. triage_finding: a real severity only, recorded with its rationale
  4. update_finding rewrites the log and calls every copy (KB, Grafana table)
  5. the role: tools == the role's, identity first

No network, no Jira, no DB. Run: python evals/test_aegis.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Aegis"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


import core.security_probe as sp  # noqa: E402
import agents.aegis.agent as ag  # noqa: E402
import core.finding_record as fr  # noqa: E402
from evals._finding_facts import ROUTE, use_fake_repo  # noqa: E402

use_fake_repo(fr)
# the second check's facts for SEC-ONODE-8-1 (a real hole): what a careful reviewer writes
CONFIRMED = dict(verdict="confirmed", severity="high",
                 input_controller="the payment gateway's answer, relayed for any buyer with no account",
                 before="a buyer can only get a pass by a charge the gateway approves",
                 gain="a pass with no transaction behind it", blast_radius="operator",
                 preconditions="the gateway answers SUCCESS with an empty txn_id",
                 reason="nothing checks the txn_id is non-empty before the pass is written",
                 evidence=f"{ROUTE}:12")

store = os.path.join(tempfile.mkdtemp(prefix="aegis_eval_"), "findings.jsonl")
FINDING = {"id": "SEC-ONODE-8-1", "issue_key": "ONODE-8", "title": "empty txn_id buys a pass",
           "severity": "high", "category": "payment_bypass", "endpoint": "POST /passes",
           "impact": "a pass with no transaction", "status": "open", "found_at": "2026-11-04T09:00:00",
           "steps": [{"request": {"method": "POST", "path": "/passes", "body": {"plate": "Z{{run}}"}},
                      "expect": {"status": 201}}]}
open(store, "w", encoding="utf-8").write(json.dumps(FINDING) + "\n")
copies = []
orig = (sp.findings_path, sp._kb_set, sp._pg_upsert, sp.replay, sp.Session)
sp.findings_path = lambda: store
sp._kb_set = lambda f: copies.append(("kb", f["status"]))
sp._pg_upsert = lambda f: copies.append(("pg", f["status"]))
sp.Session = lambda key: object()
VERDICT = {"v": sp.OPEN}
sp.replay = lambda steps, session: (VERDICT["v"], "(transcript)")
created = []
import core.tools.jira_ops as jo  # noqa: E402

orig_create = jo.create_issue_like
jo.create_issue_like = lambda like, summary, body, labels=None: created.append((like, summary, body, labels)) or {
    "success": True, "key": "ONODE-12", "url": "https://jira/browse/ONODE-12"}
try:
    print("== 1. nothing closes without a CLOSED replay ==")
    out = ag.close_finding("SEC-ONODE-8-1")
    check("an OPEN replay is refused", "NOT CLOSED" in out and "OPEN" in out, out)
    VERDICT["v"] = sp.INCONCLUSIVE
    out = ag.close_finding("SEC-ONODE-8-1")
    check("an INCONCLUSIVE replay is refused — unstable evidence is never a pass",
          "NOT CLOSED" in out and "never a pass" in out, out)
    check("...and the finding is still open", sp.load_findings()[0]["status"] == "open")

    print("\n== 2. one fix card per finding ==")
    out = ag.open_fix_card("SEC-ONODE-8-1", "too early", "no triage yet")
    check("no card before the second check confirms it (security.triage_facts)",
          "NO CARD" in out and "has not been triaged" in out and not created, out)
    ag.triage_finding("SEC-ONODE-8-1", **CONFIRMED)
    out = ag.open_fix_card("sec-onode-8-1", "Gateway SUCCESS without a txn_id must not issue a pass",
                           "ปัญหา: ...\nสิ่งที่ต้องทำ: txn_id must be a non-empty string")
    check("a card is opened in the finding's project, like the attacked card",
          "ONODE-12" in out and created and created[0][0] == "ONODE-8", (out, created))
    check("...labelled security + the finding id", created[0][3] == ["security", "SEC-ONODE-8-1"], created[0][3])
    check("...carrying the red team's steps and the replay as done-when",
          "Z{{run}}" in created[0][2] and "tools.replay_finding SEC-ONODE-8-1" in created[0][2]
          and "CLOSED" in created[0][2], created[0][2][-300:])
    f = sp.load_findings()[0]
    check("the finding moves to fixing with its card", f["status"] == "fixing" and f["fix_card"] == "ONODE-12", f)
    out = ag.open_fix_card("SEC-ONODE-8-1", "again", "again")
    check("a second card is not opened", "already has fix card ONODE-12" in out and len(created) == 1, out)

    check("...and the card carries the second check's facts", "what the hole adds: a pass with no transaction"
          in created[0][2] and "whom it reaches: operator" in created[0][2], created[0][2][:600])

    print("\n== 3. triage ==")
    check("an unknown severity is refused", "severity must be one of" in ag.triage_finding(
        "SEC-ONODE-8-1", **dict(CONFIRMED, severity="severe")))
    ag.triage_finding("SEC-ONODE-8-1", **dict(CONFIRMED, severity="medium",
                                              reason="needs a misbehaving gateway, not an internet attacker"))
    f = sp.load_findings()[0]
    check("the severity changes with its rationale kept", f["severity"] == "medium" and "misbehaving gateway" in f["note"]
          and f["triage"]["verdict"] == "confirmed", f)

    print("\n== 4. a CLOSED replay closes it, in every copy ==")
    VERDICT["v"] = sp.CLOSED
    copies.clear()
    import core.tools.jira_ops as _jo4
    _o4 = (getattr(_jo4, "get_jira_issue", None), getattr(_jo4, "add_issue_comment", None),
           getattr(_jo4, "transition_issue", None))
    BOARD, MOVES = {"ONODE-12": "To Do"}, []
    _jo4.get_jira_issue = lambda k: {"status": BOARD.get(k, "Done")}
    _jo4.add_issue_comment = lambda k, body: True
    _jo4.transition_issue = lambda k, to: MOVES.append((k, to)) or {"success": True, "to": "Won't Do"}
    try:
        out = ag.close_finding("SEC-ONODE-8-1", "fixed by ONODE-12")
        check("closed by hand while its fix card was never built → the card is closed too (SEC-ONODE-23-2)",
              MOVES and MOVES[0][0] == "ONODE-12" and "closed without being built" in out, (MOVES, out[:200]))
        sp.update_finding("SEC-ONODE-8-1", status="fixing")
        MOVES.clear()
        ag.close_finding("SEC-ONODE-8-1", "fix card ONODE-12 passed QA", card_delivered=True)
        check("…the chain's close after the card passed QA never touches the card", MOVES == [], MOVES)
        sp.update_finding("SEC-ONODE-8-1", status="fixing")
        BOARD["ONODE-12"] = "Done"
        ag.close_finding("SEC-ONODE-8-1", "fixed by ONODE-12")
        check("…nor a card already finished", MOVES == [], MOVES)
    finally:
        _jo4.get_jira_issue, _jo4.add_issue_comment, _jo4.transition_issue = _o4
    f = sp.load_findings()[0]
    check("closed, dated", "closed" in out and f["status"] == "closed" and f.get("closed_at"), f)
    check("the KB node and the Grafana row are updated too", ("kb", "closed") in copies and ("pg", "closed") in copies, copies)
    check("an unknown id is an error, not a crash", "no finding" in ag.execute_tool_dynamic(
        "replay_finding", {"finding_id": "SEC-X-9"})["output"])

    print("\n== 4b. a false positive is dismissed, and its fix card closed on the board (ONODE-20) ==")
    FP = dict(FINDING, id="SEC-ONODE-15-1", issue_key="ONODE-15", status="fixing", fix_card="ONODE-20",
              precondition=sp.DEPENDENCY, steps=[{"arm": {"method": "POST", "path": "/charge", "status": 500}},
                                                 {"request": {"method": "POST", "path": "/passes"},
                                                  "expect": {"status": 503}}])
    AT = dict(FINDING, id="SEC-ONODE-8-2", status="open", precondition=sp.ATTACKER)
    open(store, "w", encoding="utf-8").write("".join(json.dumps(x) + "\n" for x in (FP, AT)))
    moved, commented = [], []
    orig_tr, orig_cm = jo.transition_issue, jo.add_issue_comment
    jo.transition_issue = lambda key, to: moved.append((key, to)) or {"success": True, "from": "To Do", "to": "Done"}
    jo.add_issue_comment = lambda key, text: commented.append((key, text)) or True
    import tools.sync_ticket_status as sts  # noqa: E402
    orig_refresh, refreshed = sts.refresh_one, []
    sts.refresh_one = lambda key: refreshed.append(key) or "ok"
    try:
        out = ag.dismiss_finding("SEC-ONODE-15-1", "short")
        check("a dismissal without a checkable reason is refused", "needs a reason" in out and not moved, out)
        out = ag.dismiss_finding("SEC-ONODE-8-2", "the gateway was slow that day, probably nothing")
        check("a finding the attacker's own steps reproduce is NOT a false positive",
              "NOT A FALSE POSITIVE" in out and not moved, out)
        copies.clear()
        out = ag.dismiss_finding("sec-onode-15-1", "the 5xx needs the payment stub armed to answer 500 — "
                                                   "no outside attacker controls the gateway; failing closed is resilience")
        f = sp.load_findings()[0]
        check("dismissed: false_positive in every copy, dated, with the reason",
              "[SUCCESS]" in out and f["status"] == "false_positive" and f.get("closed_at")
              and "no outside attacker" in f["note"] and ("kb", "false_positive") in copies
              and ("pg", "false_positive") in copies, (out, f, copies))
        check("...its fix card is closed on the board with the reason, Won't Do preferred over Done",
              moved == [("ONODE-20", ["Won't Do", "Cancelled", "Done"])] and commented
              and commented[0][0] == "ONODE-20" and "false positive" in commented[0][1], (moved, commented))
        check("...and the KB's copy of the card's status is refreshed at once", refreshed == ["ONODE-20"], refreshed)
        check("a second dismissal is refused", "already false_positive" in ag.dismiss_finding(
            "SEC-ONODE-15-1", "again, with a long enough reason to pass"))

        # SEC-ONODE-16-2 (8 Nov 2026): an attacker-reproducible "undocumented 409" that ONODE-29 designed
        DOC = dict(FINDING, id="SEC-ONODE-16-2", issue_key="ONODE-16", status="open", precondition=sp.ATTACKER,
                   title="POST /passes returns undocumented 409", impact="the error contract lists no 409")
        with open(store, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(DOC) + "\n")
        orig_db, asked = sp.documented_behaviour, []
        sp.documented_behaviour = lambda st, key, contracts=None, values=False: asked.append((key, values)) or [
            "ONODE-29 E12: 409 {\"detail\": \"txn_id already used for a different purchase\"}"]
        try:
            out = ag.dismiss_finding("SEC-ONODE-16-2", "it is fine, the behaviour exists for a reason somewhere")
            check("a designed-behaviour dismissal must name the design (card + id)", "[ERROR]" in out
                  and "ONODE-29 E12" in out and asked == [("ONODE-16", True)], (out, asked))
            out = ag.dismiss_finding("SEC-ONODE-16-2", "ONODE-29 E12 designs this 409 and ONODE-31 B3 the "
                                                       "MISMATCH outcome; ONODE-16's contract predates both")
            f = [x for x in sp.load_findings() if x["id"] == "SEC-ONODE-16-2"][0]
            check("...naming it, the attacker-reproducible 'undocumented' finding is dismissed",
                  "[SUCCESS]" in out and f["status"] == "false_positive", (out, f))
            ACK = dict(DOC, id="SEC-ONODE-16-3", documented_by=["ONODE-29 E12"], status="open")
            with open(store, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ACK) + "\n")
            out = ag.dismiss_finding("SEC-ONODE-16-3", "ONODE-29 E12 designs this 409, so it is not a hole at all")
            check("...but a finding that says the DESIGN is the hole (documented_by) is not dismissed",
                  "NOT A FALSE POSITIVE" in out, out)
            check("a finding id or its prefix names the attacked card",
                  ag._card_key("SEC-ONODE-16-2") == "ONODE-16" and ag._card_key("SEC-ONODE-99") == "ONODE-99"
                  and ag._card_key("onode-7") == "ONODE-7", (ag._card_key("SEC-ONODE-16-2"), ag._card_key("SEC-ONODE-99")))
            sp.documented_behaviour = lambda st, key, contracts=None, values=False: []   # no design behind this one
            # SEC-ONODE-42-1 (9 Nov 2026): the evidence rests on whitespace HTTP strips before the app
            OWS = dict(FINDING, id="SEC-ONODE-42-1", issue_key="ONODE-42", status="open", precondition=sp.ATTACKER,
                       title="token comparison trims trailing whitespace", impact="a different-length token is accepted",
                       steps=[{"request": {"method": "GET", "path": "/passes/reconciliation",
                                           "headers": {"X-Reconciliation-Token": "qa-reconciliation-token "}},
                               "expect": {"status": 200}, "evidence": True}])
            with open(store, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(OWS) + "\n")
            out = ag.dismiss_finding("SEC-ONODE-42-1", "the app is fine, it is not a real problem at all")
            check("a protocol-erased finding: the reason must say what HTTP strips", "[ERROR]" in out
                  and "whitespace" in out, out)
            out = ag.dismiss_finding("SEC-ONODE-42-1", "RFC 9110 §5.5: the parser strips the trailing whitespace; "
                                                       "the app compares raw bytes")
            f = [x for x in sp.load_findings() if x["id"] == "SEC-ONODE-42-1"][0]
            check("...saying so, the attacker-reproducible finding is dismissed",
                  "[SUCCESS]" in out and f["status"] == "false_positive", (out, f))
        finally:
            sp.documented_behaviour = orig_db
    finally:
        jo.transition_issue, jo.add_issue_comment, sts.refresh_one = orig_tr, orig_cm, orig_refresh
finally:
    sp.findings_path, sp._kb_set, sp._pg_upsert, sp.replay, sp.Session = orig
    jo.create_issue_like = orig_create

print("\n== 5. the role ==")
from core.roles import load_role  # noqa: E402

role = load_role("Aegis")
check("the tools the model gets are the role's", sorted(role.tools) == sorted(ag.TOOLS), (role.tools, list(ag.TOOLS)))
check("the prompt opens with the identity", ag.SYSTEM_PROMPT.lstrip().startswith('You are "Aegis"'))
check("both blue-team guardrails are declared",
      {"security.one_fix_card", "security.close_requires_replay"} <= set(role.guardrails))
check("Aegis writes no code — no write/git tool is granted",
      not any(t in role.tools for t in ("write_file", "git_commit", "git_push", "create_pr", "run_command")))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
