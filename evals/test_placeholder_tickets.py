# -*- coding: utf-8 -*-
"""No Ticket in the graph that no Jira card matches (11 Nov 2026).

SCRUM-DEMO-1 (20 TestCases) was written into the REAL graph by evals/run_athena_eval.py — its
fixture CSV went through Athena's save, whose delivery step syncs the CSV into the KB. SCRUM-999
held 7 CodeNodes of dummy_payment.py (6 claiming to implement the real SCRUM-30); SCRUM-97/99 were
cards deleted in Jira. Three layers: a writer refuses a key that is no card (core/card_keys), the
Athena eval stubs the KB write, and the coverage check names a placeholder Ticket (Jira says 404,
or the id is no card) and a real card the graph knows only by id. Fakes only; no Jira, no Neo4j.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.card_keys import is_card_key, require_card_key  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


print("== a writer refuses a key that is no card ==")
check("SCRUM-DEMO-1 / a bare prefix / a design row are not card keys",
      not is_card_key("SCRUM-DEMO-1") and not is_card_key("PLRS") and not is_card_key("ONODE-5-DESIGN"))
check("SCRUM-6, ONODE-14, SOB2-12 are", all(map(is_card_key, ("SCRUM-6", "ONODE-14", "SOB2-12"))))
try:
    require_card_key("SCRUM-DEMO-1", "an Asset")
    raised = False
except ValueError as e:
    raised = "an Asset" in str(e)
check("require_card_key names what it refused to write", raised)

import tools.sync_test_pipeline as stp  # noqa: E402
touched = []
_drv = stp.get_neo4j_driver
stp.get_neo4j_driver = lambda: touched.append(1)
try:
    res = stp.sync_test_pipeline("SCRUM-DEMO-1", __file__)
finally:
    stp.get_neo4j_driver = _drv
check("the CSV sync refuses SCRUM-DEMO-1 before touching the graph",
      res.get("success") is False and not touched, res)

# a WELL-FORMED key Jira answers 404 for (SCRUM-97/99 came back 14 Nov through test_athena_unit)
import core.card_keys as ck  # noqa: E402
_seen = dict(ck._JIRA_SEEN)
ck._JIRA_SEEN.update({"SCRUM-97": "gone", "ONODE-56": "exists"})
stp.get_neo4j_driver = lambda: touched.append(1)
try:
    res = stp.sync_test_pipeline("SCRUM-97", __file__)
    gone_refused = res.get("success") is False and "404" in res.get("error", "") and not touched
    ck._JIRA_SEEN.pop("SCRUM-97")
    _js = ck.jira_status
    stp_status = []
    ck.jira_status = lambda k: stp_status.append(k) or "unknown"
    try:
        res2 = stp.sync_test_pipeline("SCRUM-5", os.path.join(ROOT, "no-such.csv"))
    finally:
        ck.jira_status = _js
finally:
    stp.get_neo4j_driver = _drv
    ck._JIRA_SEEN.clear()
    ck._JIRA_SEEN.update(_seen)
check("…and refuses a well-formed key Jira says is gone (404), before the graph", gone_refused, res)
check("…while a Jira that does not answer never blocks the write (it goes on to read the CSV)",
      "File not found" in str(res2.get("error", "")), res2)
check("prune and the writers ask the same Jira answer",
      "card_keys import jira_status" in open(os.path.join(ROOT, "tools", "prune_placeholder_tickets.py"),
                                             encoding="utf-8").read())

import core.media_ingest as mi  # noqa: E402
import core.tools.neo4j_ops as no  # noqa: E402
_g = no.get_neo4j_driver
no.get_neo4j_driver = lambda: touched.append(1)
try:
    mi._neo4j_set({"issue_key": "SCRUM-DEMO-1"})
    refused = False
except ValueError:
    refused = True
finally:
    no.get_neo4j_driver = _g
check("an Asset under a key that is no card is refused before the graph", refused and not touched)

print("\n== the Athena eval writes nothing to the real KB ==")
import evals.run_athena_eval as rae  # noqa: E402
_real = stp.sync_test_pipeline
try:
    rae._stub_tools("fixture")
    out = stp.sync_test_pipeline("SCRUM-DEMO-1", "x.csv")
finally:
    stp.sync_test_pipeline = _real
check("its KB sync is a stub, like git and Jira", out.get("success") and "stub" in out.get("note", ""), out)

print("\n== a placeholder is judged by Jira, never guessed ==")
from tools import prune_placeholder_tickets as pp  # noqa: E402
asked = []


def fake_jira(k):
    asked.append(k)
    return {"SCRUM-97": "gone", "SCRUM-6": "exists"}.get(k, "unknown")


cls = pp.classify(["SCRUM-DEMO-1", "SCRUM-97", "SCRUM-6", "SCRUM-5"], jira=fake_jira)
check("not a card → junk without asking Jira", "SCRUM-DEMO-1" in cls["junk"] and "SCRUM-DEMO-1" not in asked)
check("Jira 404 → junk", "SCRUM-97" in cls["junk"], cls)
check("Jira has it → not synced, kept", cls["not_synced"] == ["SCRUM-6"], cls)
check("Jira did not answer → kept, never removed", cls["unknown"] == ["SCRUM-5"], cls)

print("\n== the coverage check names both, every round ==")
from core.tools import neo4j_ops  # noqa: E402
from tools import check_kb_coverage as cov  # noqa: E402


class _R(list):
    def single(self):
        return self[0] if self else None


class _S:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        if q == pp.FIND:
            return _R([{"id": "SCRUM-DEMO-1"}, {"id": "SCRUM-97"}, {"id": "SCRUM-6"}])
        if "embedding IS NULL" in q:
            return _R([{"n": 0}])
        return _R()


class _D:
    def session(self):
        return _S()

    def close(self):
        pass


saved = neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets, cov.jira_status
neo4j_ops.get_neo4j_driver = lambda: _D()
cov.delivered_suites = lambda repo: {}
cov.code_targets = lambda: {}
cov.jira_status = fake_jira
try:
    res = cov.scan("unused")
finally:
    neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets, cov.jira_status = saved
check("SCRUM-DEMO-1 and SCRUM-97 are a 'placeholder Ticket' gap",
      ("KB", "placeholder Ticket", ["SCRUM-DEMO-1", "SCRUM-97"]) in res["gaps"], res)
check("SCRUM-6 is a 'Ticket not synced' gap", ("KB", "Ticket not synced", ["SCRUM-6"]) in res["gaps"], res)
check("…and the hint names the prune tool", "prune_placeholder_tickets" in cov.report(res), cov.report(res))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
