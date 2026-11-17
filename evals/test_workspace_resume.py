# -*- coding: utf-8 -*-
"""รอบใหม่ของการ์ดเดิม ต้องได้ branch ที่รอบก่อน push ไว้ ไม่ใช่ branch เปล่าจาก main

ทำไมมีไฟล์นี้ (1 พ.ย. 2026): ทุกรอบตั้งชื่อ branch ว่า feature/<KEY>-<agent>-<job_id> และ
job_id ใหม่ทุกรอบ ⇒ รอบใหม่**ไม่เคย**เห็นงานของรอบก่อน วัดจาก log จริง: SCRUM-37 (25 ส.ค.)
ได้ 11 branch ในบ่ายเดียว และรอบ "REVISION … on the SAME branch" ทั้งสามรอบ เริ่มจาก
origin/main โดยไม่มีโค้ดที่ reviewer เพิ่งรับไปแล้ว — ประโยคใน prompt สัญญาสิ่งที่เครื่องมือ
ไม่ได้ทำ ด่านนี้ถามเครื่องมือตัวจริง (`git_setup_workspace`) บน origin จำลอง ไม่ได้เขียนกฎ
ของมันขึ้นมาใหม่ และไม่แตะ GitHub จริง

สิ่งที่ต้องจริง:
  1. มี branch ของการ์ดนี้บน origin ที่ยังนำหน้า base → checkout ต่อ ชื่อเดิม พร้อม brief
  2. เลือกตัวที่ใหม่สุดที่ "มีงาน" — branch ที่เท่ากับ main (ahead 0) ถูกข้ามแม้ใหม่กว่า
  3. เรียกซ้ำกลางงาน (อยู่บน branch นั้นแล้ว) → ไม่ reset
  4. งานที่ยังไม่ commit ของรอบก่อน ไม่หาย (stash) ตอนสลับ
  5. OLYMPUS_FRESH_START=1 → branch ใหม่จาก main ตามเดิม ไม่มี brief
  6. branch ที่ถูกลบบน origin ไม่ถูกเลือก (prune) → ตกไปตัวถัดไปที่ยังมีงาน
  7. การ์ดที่ไม่เคยมีรอบก่อน → พฤติกรรมเดิมเป๊ะ
"""
import io
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OLYMPUS_FRESH_START", None)

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, extra))


def git(cwd, *args, date=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


def commit_file(cwd, rel, text, msg, date):
    full = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    io.open(full, "w", encoding="utf-8").write(text)
    git(cwd, "add", rel)
    git(cwd, "commit", "-q", "-m", msg, date=date)


# ---------------------------------------------------------------- origin จำลอง
tmp = tempfile.mkdtemp(prefix="ws_resume_")
bare = os.path.join(tmp, "resumeproj.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
seed = os.path.join(tmp, "seed")
git(tmp, "clone", "-q", bare, seed)
commit_file(seed, "README.md", "seed\n", "init", "2026-10-01T10:00:00")
git(seed, "push", "-q", "origin", "main")

# รอบเก่าสุด: มีงาน (old0)
git(seed, "checkout", "-q", "-b", "feature/RSM-1-hephaestus-manual_old0")
commit_file(seed, "src/zero.py", "ZERO = 0\n", "Add zero.py (old0)", "2026-10-02T10:00:00")
git(seed, "push", "-q", "origin", "feature/RSM-1-hephaestus-manual_old0")
# รอบใหม่กว่า: มีงาน (old1) — ตัวที่ต้องถูกเลือก
git(seed, "checkout", "-q", "-b", "feature/RSM-1-hephaestus-manual_old1", "main")
commit_file(seed, "src/a.py", "A = 1\n", "Add a.py (old1)", "2026-10-03T10:00:00")
commit_file(seed, "tests/test_a.py", "def test_a():\n    assert 1\n", "Test a (old1)", "2026-10-03T11:00:00")
git(seed, "push", "-q", "origin", "feature/RSM-1-hephaestus-manual_old1")
# main ขยับทีหลังสุด แล้วมี branch ที่ชี้ main เป๊ะ (ahead 0) ซึ่งใหม่สุดตาม committerdate
git(seed, "checkout", "-q", "main")
commit_file(seed, "CHANGELOG.md", "later\n", "main moved on", "2026-10-09T10:00:00")
git(seed, "push", "-q", "origin", "main")
git(seed, "branch", "feature/RSM-1-hephaestus-manual_empty", "main")
git(seed, "push", "-q", "origin", "feature/RSM-1-hephaestus-manual_empty")

# ---------------------------------------------------------------- ชี้ Olympus ไปที่ origin จำลอง
os.environ["DEV_REPO_URL_RSM"] = bare
from core.config import settings  # noqa: E402
from core.agent_context import set_issue_key  # noqa: E402
import core.tools.git_ops as _go  # noqa: E402

# the simulated origin is not on GitHub: answer "cannot ask" like a machine without gh would,
# unless a case below sets PR states explicitly
PR_STATES = {}
_go._pr_states = lambda ws, branch: PR_STATES.get(branch)
from core.tools.git_ops import git_setup_workspace  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
settings.BASE_WORKSPACE_DIR = os.path.join(tmp, "WorkSpace")
set_issue_key("RSM-1")
ws = settings.AGENT_WORKSPACE
check("ตั้ง workspace ไปที่ origin จำลองได้ (ไม่แตะ repo จริง)",
      ws.startswith(settings.BASE_WORKSPACE_DIR) and settings.TARGET_REPO_URL == bare,
      "ws=%s url=%s" % (ws, settings.TARGET_REPO_URL))
# clone ไว้ก่อนและวาง .venv เปล่า เพื่อข้ามขั้น venv/pip (ช้า และไม่ใช่สิ่งที่ด่านนี้ถาม)
os.makedirs(os.path.dirname(ws), exist_ok=True)
git(os.path.dirname(ws), "clone", "-q", "--no-checkout", bare, ws)
os.makedirs(os.path.join(ws, ".venv"), exist_ok=True)


def current_branch():
    return git(ws, "branch", "--show-current")


# ---------------------------------------------------------------- 1+2: resume ตัวใหม่สุดที่มีงาน
print("\n== 1-2. รอบใหม่ต่อจาก branch รอบก่อนที่ยังมีงาน ==")
r = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new1")
check("setup สำเร็จ", r.startswith("✅"), r[:300])
check("branch คือของรอบก่อน (old1) ไม่ใช่ manual_new1",
      current_branch() == "feature/RSM-1-hephaestus-manual_old1", current_branch())
check("branch ที่ ahead 0 (empty) ถูกข้ามแม้ใหม่กว่า", "manual_empty" not in r)
check("old0 ไม่ถูกเลือก (เก่ากว่า old1)", "manual_old0" not in r)
check("ไฟล์ของรอบก่อนอยู่ใน workspace", os.path.exists(os.path.join(ws, "src", "a.py")))
check("ผลลัพธ์มี brief ♻️ RESUMED", "♻️ RESUMED feature/RSM-1-hephaestus-manual_old1" in r)
check("brief บอก commit ของรอบก่อน", "Add a.py (old1)" in r and "Test a (old1)" in r)
check("brief บอกไฟล์ที่เปลี่ยน", "src/a.py" in r and "tests/test_a.py" in r)
check("brief นับ commit ถูก (2)", "pushed 2 commit(s)" in r, r)
check("brief ห้าม agent ตัดสินใจทิ้งงานเอง", "OLYMPUS_FRESH_START" in r)

# ---------------------------------------------------------------- 3: เรียกซ้ำกลางงาน
print("\n== 3. เรียกซ้ำกลางงาน ไม่ reset ==")
io.open(os.path.join(ws, "src", "wip.py"), "w", encoding="utf-8").write("WIP = True\n")
r2 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new1")
check("ยังอยู่ branch เดิม", current_branch() == "feature/RSM-1-hephaestus-manual_old1")
check("ไฟล์ที่กำลังทำยังอยู่", os.path.exists(os.path.join(ws, "src", "wip.py")))

# ---------------------------------------------------------------- 3b: a NEW round on the same branch
print("\n== 3b. a NEW round on the branch it is already on starts from the last commit ==")
# ONODE-29 r25 (7 Nov 2026): a BLOCKED round left a truncated spec uncommitted; the next round
# resumed the same branch, skipped the reset, read the broken file and rewrote a passing suite
r2b = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_newround")
check("same branch, new job: the leftovers are stashed and named in the result",
      current_branch() == "feature/RSM-1-hephaestus-manual_old1" and not os.path.exists(os.path.join(ws, "src", "wip.py"))
      and "previous round left UNCOMMITTED" in r2b and "src/wip.py" in r2b, r2b[-400:])
check("…recoverable from the stash", "previous-round" in git(ws, "stash", "list"))
io.open(os.path.join(ws, "src", "wip2.py"), "w", encoding="utf-8").write("WIP = 2\n")
r2c = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_newround")
check("the same job calling again mid-round keeps its work", os.path.exists(os.path.join(ws, "src", "wip2.py"))
      and "UNCOMMITTED" not in r2c)
os.remove(os.path.join(ws, "src", "wip2.py"))

# ---------------------------------------------------------------- 4+5: fresh start แบบตั้งใจ
print("\n== 4-5. OLYMPUS_FRESH_START=1 → เริ่มจาก main แต่งานค้างไม่หาย ==")
os.environ["OLYMPUS_FRESH_START"] = "1"
try:
    r3 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new2")
finally:
    os.environ.pop("OLYMPUS_FRESH_START", None)
check("branch ใหม่ตามชื่อรอบนี้", current_branch() == "feature/RSM-1-hephaestus-manual_new2",
      current_branch())
check("ไม่มี brief", "RESUMED" not in r3)
check("เริ่มจาก main จริง (ไม่มี src/a.py)", not os.path.exists(os.path.join(ws, "src", "a.py")))
check("บอกว่า based on origin/main", "Based on origin/main" in r3, r3[:300])
stash = git(ws, "stash", "list")
check("งานที่ยังไม่ commit ถูก stash ไว้ ไม่ถูกลบ", "auto/feature/RSM-1-hephaestus-manual_old1" in stash, stash)

# ---------------------------------------------------------------- 6: branch ที่ลบบน origin ต้องไม่ถูกเลือก
print("\n== 6. branch ที่ถูกลบบน origin ไม่ถูกเลือก → ตกไป old0 ==")
git(seed, "push", "-q", "origin", "--delete", "feature/RSM-1-hephaestus-manual_old1")
r4 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new3")
check("resume old0 แทน (ตัวเดียวที่เหลือและมีงาน)",
      current_branch() == "feature/RSM-1-hephaestus-manual_old0", current_branch())
check("brief ของ old0", "Add zero.py (old0)" in r4 and "manual_old1" not in r4)

# ---------------------------------------------------------------- 7: การ์ดที่ไม่มีรอบก่อน
print("\n== 6b. branch ที่ PR merge หรือปิดไปแล้ว ไม่ถูก resume (PLRS-50, 1 พ.ย.) ==")
# squash merge ทิ้ง branch ไว้ "นำหน้า 1" ตลอดไป — PLRS-50 จะ resume PR #52 ที่ merge ไป 3 เดือนก่อน
PR_STATES["feature/RSM-1-hephaestus-manual_old0"] = {"MERGED"}
r6 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new4")
check("PR merged → ไม่ resume เริ่มจาก main", current_branch() == "feature/RSM-1-hephaestus-manual_new4"
      and "RESUMED" not in r6 and "Based on origin/main" in r6, r6[:200])
PR_STATES["feature/RSM-1-hephaestus-manual_old0"] = {"CLOSED"}
r7 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new5")
check("PR ปิดทิ้ง (reject) → ไม่ resume", current_branch() == "feature/RSM-1-hephaestus-manual_new5"
      and "RESUMED" not in r7, r7[:200])
PR_STATES["feature/RSM-1-hephaestus-manual_old0"] = {"CLOSED", "OPEN"}
r8 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new6")
check("มี PR เปิดอยู่ (เปิดใหม่หลังปิด) → resume ตามเดิม",
      current_branch() == "feature/RSM-1-hephaestus-manual_old0" and "RESUMED" in r8, r8[:200])
PR_STATES.clear()

print("\n== 6c. branch ที่ตามหลัง main เกินขีด = ประวัติ ไม่ใช่รอบก่อน (ไม่ต้องพึ่ง GitHub) ==")
# PLRS-50 MCP round (2 Nov): gh could not be asked, the fallback resumed a rejected branch 73 behind
PR_STATES.clear()
os.environ["OLYMPUS_RESUME_MAX_BEHIND"] = "0"        # old0 is behind main → over the limit
r9 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new7")
check("เกินขีดตามหลัง → ไม่ resume เริ่มจาก main", current_branch() == "feature/RSM-1-hephaestus-manual_new7"
      and "RESUMED" not in r9 and "Based on origin/main" in r9, r9[:200])
os.environ["OLYMPUS_RESUME_MAX_BEHIND"] = "30"
r10 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new8")
check("อยู่ในขีด → resume ตามเดิม", current_branch() == "feature/RSM-1-hephaestus-manual_old0"
      and "RESUMED" in r10, r10[:200])
os.environ.pop("OLYMPUS_RESUME_MAX_BEHIND", None)

print("\n== 7. การ์ดใหม่ พฤติกรรมเดิม ==")
set_issue_key("RSM-2")
r5 = git_setup_workspace("RSM-2", agent_name="hephaestus", job_id="manual_x")
check("branch ตามชื่อรอบนี้", current_branch() == "feature/RSM-2-hephaestus-manual_x", current_branch())
check("ไม่มี brief", "RESUMED" not in r5 and "Based on origin/main" in r5)

print("\n== 8. a fresh branch never reuses a finished PR's name (ONODE-10, 3 Nov 2026) ==")
# Prometheus's fixed `feature/<KEY>-hephaestus-design` was recreated under the name of PR #8,
# already merged — every reader then skipped the revised contract as finished business
PR_STATES["feature/RSM-3-hephaestus-design"] = {"MERGED"}
PR_STATES["feature/RSM-3-hephaestus-design-r2"] = {"CLOSED"}
set_issue_key("RSM-3")
git_setup_workspace("RSM-3", agent_name="hephaestus", job_id="design")
check("the name of a merged and a closed PR are both skipped → -r3",
      current_branch() == "feature/RSM-3-hephaestus-design-r3", current_branch())
PR_STATES["feature/RSM-4-hephaestus-design"] = {"OPEN"}
set_issue_key("RSM-4")
git_setup_workspace("RSM-4", agent_name="hephaestus", job_id="design")
check("an OPEN PR's name is live work — kept", current_branch() == "feature/RSM-4-hephaestus-design",
      current_branch())

print("\n== 9. a resumed branch catches up with main (ONODE-12, 4 Nov 2026) ==")
# Artemis resumed a branch cut before the CSV it implements was fixed on main; his workspace kept
# the old CSV and the fidelity gate checked the spec against the wrong rows
set_issue_key("RSM-1")
r11 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new9")
own = {"feature/RSM-1-hephaestus-manual_old0": "zero.py", "feature/RSM-1-hephaestus-manual_old1": "a.py"}
check("resumed an earlier round's branch (behind main)", "RESUMED" in r11 and current_branch() in own,
      current_branch())
check("main's newer file is in the workspace now", os.path.exists(os.path.join(ws, "CHANGELOG.md")))
check("the brief says what was merged", "Merged 1 new commit" in r11, r11[-300:])
check("the branch's own work is intact",
      os.path.exists(os.path.join(ws, "src", own.get(current_branch(), "?"))))
check("main is no longer ahead of the branch",
      git(ws, "rev-list", "--count", "HEAD..origin/main") == "0")

print("\n== 10. the card's branch is SHARED: the designer's commits survive the developer (ONODE-69, 16 Nov 2026) ==")
# Four contract revisions were pushed to the branch while the developer's clone sat on it. The clone
# resumed "already on the branch" without them, and its next push — a non-fast-forward — was FORCED:
# the revisions vanished, the PR merged the contract's first draft over its latest, and gate 2 then
# refused the delivered CSV for citing obligations "this card's contract does not have".
from core.tools.git_ops import git_push  # noqa: E402
from core.contract_store import contract_rel  # noqa: E402 — the one place that knows the path

CREL = contract_rel("RSM-1")

br = current_branch()
git(ws, "config", "user.email", "dev@t")
git(ws, "config", "user.name", "Hephaestus")
git(seed, "fetch", "-q", "origin")
git(seed, "checkout", "-q", "-B", br, "origin/" + br)
commit_file(seed, CREL, '{"v": 2}\n', "Design(RSM-1): revision 2", "2026-11-16T10:00:00")
git(seed, "push", "-q", "origin", br)
rev2 = git(seed, "rev-parse", "HEAD")
commit_file(ws, "src/dev.py", "DEV = 1\n", "RSM-1: developer's unpushed work", "2026-11-16T10:05:00")
r12 = git_setup_workspace("RSM-1", agent_name="hephaestus", job_id="manual_new10")
check("a resumed clone takes what was pushed to its branch since it last looked",
      os.path.exists(os.path.join(ws, *CREL.split("/")))
      and git(ws, "merge-base", "--is-ancestor", rev2, "HEAD") == "", r12[-400:])
check("…and the brief says whose commits came and to read the contract again",
      "pushed to this branch by someone else" in r12 and "Design(RSM-1): revision 2" in r12
      and "Read the contract again" in r12, r12[-500:])
check("…the developer's own unpushed commit is still there", os.path.exists(os.path.join(ws, "src", "dev.py")))

commit_file(seed, CREL, '{"v": 3}\n', "Design(RSM-1): revision 3", "2026-11-16T10:10:00")
git(seed, "push", "-q", "origin", br)
rev3 = git(seed, "rev-parse", "HEAD")
commit_file(ws, "src/dev2.py", "DEV = 2\n", "RSM-1: more developer work", "2026-11-16T10:12:00")
p1 = git_push()
git(seed, "fetch", "-q", "origin")
check("a push that origin refuses as non-fast-forward MERGES origin's commits and pushes — never forces",
      p1.startswith("✅ Push Success") and "after merging 1 commit(s)" in p1 and "Forced" not in p1, p1)
check("…the designer's revision is still on the branch, under the developer's work",
      git(seed, "merge-base", "--is-ancestor", rev3, "origin/" + br) == ""
      and git(seed, "show", "origin/%s:%s" % (br, CREL)).strip() == '{"v": 3}'
      and git(seed, "show", "origin/%s:src/dev2.py" % br).strip() == "DEV = 2")
check("…and the developer is told what arrived", "Design(RSM-1): revision 3" in p1 and "read the contract again" in p1, p1)

git(seed, "merge", "-q", "--ff-only", "origin/" + br)
commit_file(seed, "src/dev2.py", "DEV = 'designer'\n", "someone else edits the same file", "2026-11-16T10:20:00")
git(seed, "push", "-q", "origin", br)
theirs = git(seed, "rev-parse", "HEAD")
commit_file(ws, "src/dev2.py", "DEV = 'developer'\n", "RSM-1: conflicting edit", "2026-11-16T10:21:00")
p2 = git_push()
git(seed, "fetch", "-q", "origin")
check("commits that CONFLICT are not overwritten: the push fails and names the files",
      p2.startswith("❌ Push Failed") and "src/dev2.py" in p2 and "NOTHING was pushed" in p2, p2)
check("…origin still holds the other side's commit", git(seed, "rev-parse", "origin/" + br) == theirs)
check("…and the clone is not left in the middle of a merge",
      not os.path.exists(os.path.join(ws, ".git", "MERGE_HEAD"))
      and io.open(os.path.join(ws, "src", "dev2.py"), encoding="utf-8").read().strip() == "DEV = 'developer'")
os.environ["OLYMPUS_FRESH_START"] = "1"
try:
    p3 = git_push()
finally:
    os.environ.pop("OLYMPUS_FRESH_START", None)
git(seed, "fetch", "-q", "origin")
check("only a person's explicit fresh start discards what is on origin",
      "Forced, fresh start" in p3 and git(seed, "show", "origin/%s:src/dev2.py" % br).strip() == "DEV = 'developer'", p3)

print("\n%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
