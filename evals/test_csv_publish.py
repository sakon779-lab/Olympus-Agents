# -*- coding: utf-8 -*-
"""SCRUM-64: CSV ที่ผ่าน gate 2 ต้องถูก merge จริง ไม่งั้น Artemis มองไม่เห็น

เคสจริง (SCRUM-37, 25 ส.ค.): PR ของ test design ค้าง 5 ใบ (รอบละใบ) ทุกใบผ่าน gate 2 แล้ว
แต่ไม่มีใคร merge → Artemis อ่าน test_designs/SCRUM-37.csv จาก main ของตัวเองไม่เจอ →
หยุดตาม NO-CSV guard ทุกรอบ = review ที่ไม่มีใครลงมือต่อ (ช่องเดียวกับที่ gate 3 เคยมี)
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["A2A_CHOREOGRAPHY"] = "off"

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import a2a.choreography as ch

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


GIT_CALLS = []
SUBPROC = []


class FakeCompleted:
    def __init__(self, rc=0, err=""):
        self.returncode, self.stderr, self.stdout = rc, err, ""


def fake_git(cmd, cwd=None, **kw):
    GIT_CALLS.append((cmd, cwd))
    if "rev-parse --abbrev-ref HEAD" in cmd:
        return FAKE_BRANCH
    return ""


import subprocess as _sp

orig_git = ch.run_git_cmd
orig_run = _sp.run
FAKE_BRANCH = "feature/SCRUM-37-Athena-qa_fd01881d\n"
try:
    ch.run_git_cmd = fake_git
    _sp.run = lambda *a, **kw: (SUBPROC.append(a[0]), FakeCompleted())[1]

    print("== gate 2 ผ่าน -> merge PR ของ CSV แล้วรีเฟรช checkout ของ Artemis ==")
    GIT_CALLS.clear(); SUBPROC.clear()
    out = ch._merge_athena_csv_pr("SCRUM-37")
    check("gh pr merge was called on Athena's branch",
          any(c[:3] == ["gh", "pr", "merge"] and "SCRUM-37-Athena" in c[3] for c in SUBPROC))
    check("...with --delete-branch so the next round starts clean",
          any("--delete-branch" in c for c in SUBPROC))
    check("Artemis's checkout is refreshed to origin/main",
          any("reset --hard origin/main" in c for c, _ in GIT_CALLS))
    check("outcome reports what happened", "merged" in out and "Artemis" in out)

    print("== อยู่บน main อยู่แล้ว -> ไม่มีอะไรให้ merge ==")
    FAKE_BRANCH = "main\n"
    GIT_CALLS.clear(); SUBPROC.clear()
    out = ch._merge_athena_csv_pr("SCRUM-37")
    check("no merge attempted from main", SUBPROC == [] and "no test-design branch" in out)

    print("== merge ล้ม -> รายงานเหตุผล ไม่เงียบ ==")
    FAKE_BRANCH = "feature/SCRUM-37-Athena-qa_x\n"
    _sp.run = lambda *a, **kw: FakeCompleted(rc=1, err="not mergeable: conflicts")
    out = ch._merge_athena_csv_pr("SCRUM-37")
    check("failure surfaces the reason", "merge failed" in out and "conflicts" in out)

    print("== merge ลงแล้ว แต่ gh exit != 0 (ลบ branch ไม่ได้: GitHub 502) -> ไม่ใช่ merge ล้ม ==")
    # ONODE-24 (6 Nov 2026): PR #25 merged, `--delete-branch` got HTTP 502, gh exited 1, the chain
    # logged "merge failed", never emitted code.merged and quiesced with Hermes never started.
    def run_502(*a, **kw):
        cmd = a[0]
        SUBPROC.append(cmd)
        if cmd[:3] == ["gh", "pr", "view"]:
            r = FakeCompleted(rc=0); r.stdout = "MERGED\n"; return r
        if cmd[:3] == ["gh", "pr", "merge"]:
            return FakeCompleted(rc=1, err="failed to delete remote branch feature/x: HTTP 502: Server Error")
        return FakeCompleted()
    _sp.run = run_502
    GIT_CALLS.clear(); SUBPROC.clear()
    out = ch._merge_athena_csv_pr("SCRUM-37")
    check("CSV merge: GitHub says MERGED → reported as merged, Artemis refreshed",
          "merged" in out and "merge failed" not in out and any("reset --hard origin/main" in c for c, _ in GIT_CALLS))
    check("...the PR state was actually asked for", any(c[:3] == ["gh", "pr", "view"] for c in SUBPROC))
    FAKE_BRANCH = "feature/SCRUM-37-hephaestus-x\n"
    orig_label = ch._label_ai_merged
    ch._label_ai_merged = lambda key: None
    try:
        check("code merge: GitHub says MERGED → True (code.merged can follow)", ch._merge_hephaestus_pr("SCRUM-37") is True)
        def run_open(*a, **kw):
            cmd = a[0]
            if cmd[:3] == ["gh", "pr", "view"]:
                r = FakeCompleted(rc=0); r.stdout = "OPEN\n"; return r
            return FakeCompleted(rc=1, err="not mergeable: conflicts")
        _sp.run = run_open
        check("code merge: GitHub says OPEN → still a failure", ch._merge_hephaestus_pr("SCRUM-37") is False)
        out = ch._merge_athena_csv_pr("SCRUM-37")
        check("CSV merge: GitHub says OPEN → still 'merge failed'", "merge failed" in out)
    finally:
        ch._label_ai_merged = orig_label
    FAKE_BRANCH = "feature/SCRUM-37-Athena-qa_x\n"

    print("== OLY-56: gate 2 approval HOLDS the CSV PR; the card's code merging publishes it ==")
    called = []
    orig_merge = ch._merge_athena_csv_pr
    ch._merge_athena_csv_pr = lambda k: called.append(k) or "merged x"
    try:
        os.environ.pop("CSV_MERGE_AT", None)
        ch.on_testcsv_approved({"payload": {"issue_key": "SCRUM-37"}})
        check("default: approval merges nothing (ONODE-106's rows reached QA main before its code)", called == [])
        os.environ["CSV_MERGE_AT"] = "approved"
        ch.on_testcsv_approved({"payload": {"issue_key": "SCRUM-37"}})
        check("CSV_MERGE_AT=approved: approval publishes the CSV, as before", called == ["SCRUM-37"])
    finally:
        os.environ.pop("CSV_MERGE_AT", None)
        ch._merge_athena_csv_pr = orig_merge

    import json as _json
    import tempfile as _tf
    OPEN = [{"number": 380, "headRefName": "feature/ONODE-106-Athena-auto_b"},
            {"number": 375, "headRefName": "feature/ONODE-106-Athena-auto_a"},
            {"number": 377, "headRefName": "feature/ONODE-1060-Athena-x"},
            {"number": 376, "headRefName": "feature/ONODE-107-Athena-y"},
            {"number": 378, "headRefName": "feature/ONODE-106-hephaestus-design"}]

    def run_list(*a, **kw):
        cmd = a[0]
        SUBPROC.append(cmd)
        if cmd[:3] == ["gh", "pr", "list"]:
            r = FakeCompleted(rc=0); r.stdout = _json.dumps(OPEN); return r
        return FakeCompleted()
    _sp.run = run_list
    _ws = _tf.mkdtemp()
    _orig_ws = type(settings).AGENT_WORKSPACE
    type(settings).AGENT_WORKSPACE = property(lambda self: _ws)
    try:
        GIT_CALLS.clear(); SUBPROC.clear()
        FAKE_BRANCH = "feature/ONODE-200-Athena-other\n"   # Athena has moved on to another card
        out = ch._merge_card_csv_prs("onode-106")
        merged = [c[3] for c in SUBPROC if c[:3] == ["gh", "pr", "merge"]]
        check("the card's open test-design PRs are found by the CARD, not Athena's current branch",
              merged == ["375", "380"], merged)
        check("...ONODE-1060 / ONODE-107 / the developer's PR are not touched",
              not {"377", "376", "378"} & set(merged), merged)
        check("...and Artemis's checkout is refreshed", any("reset --hard origin/main" in c for c, _ in GIT_CALLS))
        check("...the outcome names what merged", "#375" in out and "#380" in out, out)
        OPEN[:] = []
        SUBPROC.clear()
        check("nothing open -> nothing merged, said so",
              ch._merge_card_csv_prs("ONODE-106") == "no open test-design PR"
              and not any(c[:3] == ["gh", "pr", "merge"] for c in SUBPROC))

        import agents.hermes.agent as _hermes
        _orig_deploy = _hermes.run_hermes_deploy
        order = []
        _orig_cards = ch._merge_card_csv_prs
        ch._merge_card_csv_prs = lambda k: order.append(("csv", k)) or "merged test-design PR #1"
        _hermes.run_hermes_deploy = lambda k: order.append(("deploy", k)) or "✅ deployed"
        try:
            ch.on_code_merged({"payload": {"issue_key": "ONODE-106"}})
            check("code.merged publishes the test design BEFORE Hermes deploys",
                  order[:2] == [("csv", "ONODE-106"), ("deploy", "ONODE-106")], order)
        finally:
            _hermes.run_hermes_deploy = _orig_deploy
            ch._merge_card_csv_prs = _orig_cards
    finally:
        type(settings).AGENT_WORKSPACE = _orig_ws
finally:
    ch.run_git_cmd = orig_git
    _sp.run = orig_run

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
