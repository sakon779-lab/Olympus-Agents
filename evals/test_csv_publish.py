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


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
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

    print("== handler เรียกใช้จริงตอน testcsv.approved ==")
    called = []
    orig_merge = ch._merge_athena_csv_pr
    ch._merge_athena_csv_pr = lambda k: called.append(k) or "merged x"
    try:
        ch.on_testcsv_approved({"payload": {"issue_key": "SCRUM-37"}})
        check("approval publishes the CSV", called == ["SCRUM-37"])
    finally:
        ch._merge_athena_csv_pr = orig_merge
finally:
    ch.run_git_cmd = orig_git
    _sp.run = orig_run

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
