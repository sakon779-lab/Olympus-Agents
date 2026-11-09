# -*- coding: utf-8 -*-
"""design contract อยู่ใน repo ของโปรเจกต์ (.olympus/contracts/<KEY>.json) — ด่านของการย้าย 1 พ.ย. 2026

ถามเครื่องมือตัวจริงบน origin จำลอง (ไม่แตะ GitHub, ไม่แตะ KB, ไม่เรียก LLM):
  1. Prometheus save → ไฟล์อยู่ใน clone ของตัวเอง บน branch feature/<KEY>-hephaestus-design
  2. publish → commit + push ไปที่ origin **ก่อน** ถึง KB (KB ได้สำเนาเดียวกับที่อยู่บน git)
  3. โปรเซสที่ไม่มี clone (Apollo) อ่านใบนั้นผ่าน git ได้ และ "delivered" ยังว่างเพราะยังไม่ถึง main
  4. Hephaestus setup workspace ของการ์ดเดียวกัน → resume branch นั้น → ไฟล์อยู่ใน workspace ของมัน
     และด่านที่อ่าน contract ในโปรเซสของมัน (_retired_messages) เห็นค่าจริง
  5. Hephaestus push โค้ดบน branch → Prometheus แก้ contract (revision) → publish ต้อง rebase ทับโค้ด
     ไม่ force, origin ได้ทั้งโค้ดและ contract v2
  6. merge เข้า main → delivered_contracts เห็น v2 · publish จากโปรเซสที่ไม่มีไฟล์ไม่สร้าง commit
  7. compat gate รับ priors แบบ mapping (ที่ Themis ใช้) ได้เหมือน dir
"""
import io
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OLYMPUS_FRESH_START", None)
os.environ["RECORD_HISTORY"] = "0"

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


# ---------------------------------------------------------------- origin จำลอง
tmp = tempfile.mkdtemp(prefix="contract_repo_")
bare = os.path.join(tmp, "CIR.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
seed = os.path.join(tmp, "seed")
git(tmp, "clone", "-q", bare, seed)
io.open(os.path.join(seed, "README.md"), "w", encoding="utf-8").write("seed\n")
git(seed, "add", "README.md")
git(seed, "commit", "-q", "-m", "init")
git(seed, "push", "-q", "origin", "main")


def preclone(name):
    """clone ล่วงหน้าพร้อม .venv เปล่า ให้ git_setup_workspace ข้ามขั้นสร้าง venv/pip"""
    ws = os.path.join(tmp, name)
    git(tmp, "clone", "-q", bare, ws)
    os.makedirs(os.path.join(ws, ".venv"), exist_ok=True)
    return ws


# ---------------------------------------------------------------- ชี้ Olympus ไปที่ origin จำลอง
os.environ["DEV_REPO_URL_CIR"] = bare
from core.config import settings  # noqa: E402
from core.agent_context import set_issue_key  # noqa: E402

settings.BASE_WORKSPACE_DIR = tmp
set_issue_key("CIR-7")
settings.CURRENT_AGENT_NAME = "Prometheus"
ws_prom = preclone("CIR_Prometheus")
check("workspace ของ Prometheus ตามกฎเดียวกับ AGENT_WORKSPACE", settings.AGENT_WORKSPACE == ws_prom,
      settings.AGENT_WORKSPACE)

import core.contract_store as cs  # noqa: E402
import agents.prometheus.agent as pa  # noqa: E402
import core.tools.apollo_client as ac  # noqa: E402
import core.tools.knowledge_ops as ko  # noqa: E402
import core.tools.jira_ops as jo  # noqa: E402
import core.tools.chunking as ch  # noqa: E402

KB = {}
ko.save_knowledge = lambda **kw: KB.update({kw["issue_key"]: kw["technical_spec"]})
jo.create_or_update_design_subtask = lambda **kw: {"success": False, "error": "stub"}
ch.contract_sections = lambda c: []

V1 = {"ticket": "CIR-7", "summary": "answer check", "endpoints": [{"method": "POST", "path": "/x"}],
      "retired_messages": ["Old wording"]}

print("== 1. save → ไฟล์ใน clone ของ Prometheus บน branch ที่ Hephaestus resume ได้ ==")
json_path, md_path = pa._persist_contract(V1, "CIR-7.json")
check("ไฟล์อยู่ที่ <workspace>/.olympus/contracts/CIR-7.json",
      json_path == cs.contract_path_in(ws_prom, "CIR-7") and os.path.isfile(json_path), json_path)
check("มี .md คู่กัน", os.path.isfile(md_path))
branch = git(ws_prom, "branch", "--show-current")
check("branch = feature/CIR-7-hephaestus-design", branch == cs.design_branch("CIR-7"), branch)
st = git(ws_prom, "status", "--porcelain")
check("ยังไม่ commit (save = แค่ไฟล์)", "?? .olympus/" in st or "CIR-7.json" in st, st)

print("== 2. publish → commit + push ก่อน KB ==")
out = ac.publish_design_contract("CIR-7")
check("publish สำเร็จ", out.startswith("✅"), out)
check("บอกว่า commit+push แล้ว", "committed and pushed to origin/" + branch in out, out)
on_origin = git(seed, "fetch", "-q", "origin") or git(
    seed, "show", f"origin/{branch}:.olympus/contracts/CIR-7.json")
check("origin มีไฟล์บน branch นั้น", json.loads(on_origin) == V1)
check("KB ได้สำเนาเดียวกับ git", json.loads(KB.get("CIR-7-DESIGN", "{}")) == V1)
check("ข้อความ commit = Design(KEY): summary",
      git(seed, "log", "-1", "--format=%s", f"origin/{branch}") == "Design(CIR-7): answer check")

print("== 3. โปรเซสที่ไม่มี clone อ่านผ่าน git ==")
settings.CURRENT_AGENT_NAME = "Apollo"
check("contract_from_git เห็นใบบน branch ของการ์ด", cs.contract_from_git("CIR-7") == V1)
check("delivered ยังว่าง — ยังไม่ถึง main", cs.delivered_contracts("CIR") == [])
on_disk, published, changed = ac.contract_copies("CIR-7")
check("contract_copies: git ↔ KB ตรงกัน", on_disk == V1 and changed == [], (on_disk, changed))

print("== 4. Hephaestus resume branch เดียวกัน เห็นไฟล์ในโปรเซสตัวเอง ==")
settings.CURRENT_AGENT_NAME = "Hephaestus"
ws_heph = preclone("CIR_Hephaestus")
from core.tools.git_ops import git_setup_workspace  # noqa: E402

msg = str(git_setup_workspace("CIR-7", agent_name="hephaestus", job_id="manual_x1"))
check("setup resume branch ของ design", f"RESUMED {branch}" in msg, msg[:200])
check("ไฟล์อยู่ใน workspace ของ Hephaestus", os.path.isfile(cs.contract_path("CIR-7")),
      cs.contract_path("CIR-7"))
from core.tools.file_ops import _retired_messages  # noqa: E402

check("ด่านในโปรเซส Hephaestus อ่าน retired_messages จากใบนั้นได้", _retired_messages() == ["Old wording"])

print("== 5. Hephaestus push โค้ด → Prometheus revision ต้อง rebase ทับ ไม่ force ==")
io.open(os.path.join(ws_heph, "src.py"), "w", encoding="utf-8").write("X = 1\n")
git(ws_heph, "add", "src.py")
git(ws_heph, "commit", "-q", "-m", "CIR-7: code")
git(ws_heph, "push", "-q", "origin", branch)

settings.CURRENT_AGENT_NAME = "Prometheus"
V2 = dict(V1, summary="answer check v2")
pa._persist_contract(V2, "CIR-7.json")
check("revision ไม่ checkout ซ้ำ (ยังอยู่ branch เดิม)", git(ws_prom, "branch", "--show-current") == branch)
out = ac.publish_design_contract("CIR-7")
check("publish v2 สำเร็จแม้ origin ขยับ", out.startswith("✅"), out)
git(seed, "fetch", "-q", "origin")
log = git(seed, "log", "--format=%s", f"origin/{branch}").splitlines()
check("origin: v2 ทับโค้ด ไม่ทิ้งโค้ด (3 commit, โค้ดอยู่กลาง)",
      log[:3] == ["Design(CIR-7): answer check v2", "CIR-7: code", "Design(CIR-7): answer check"], log)
cs._FROM_GIT_CACHE.clear()
settings.CURRENT_AGENT_NAME = "Apollo"
check("contract_from_git ได้ v2", (cs.contract_from_git("CIR-7") or {}).get("summary") == "answer check v2")

print("== 6. merge เข้า main → delivered เห็น · publish โดยไม่มีไฟล์ = ไม่ commit ==")
git(seed, "checkout", "-q", "main")
git(seed, "merge", "-q", "--no-edit", f"origin/{branch}")
git(seed, "push", "-q", "origin", "main")
cs._DELIVERED_CACHE.clear()
cs._LAST_FETCH.clear()
delivered = cs.delivered_contracts("CIR")
check("delivered มี CIR-7 v2", [k for k, _c, _t in delivered] == ["CIR-7"]
      and delivered[0][1]["summary"] == "answer check v2", delivered)
before = git(seed, "rev-parse", f"origin/{branch}")
out = ac.publish_design_contract("CIR-7")          # Apollo context: no local file
check("publish จาก git copy", out.startswith("✅") and "copy on the project's git" in out, out)
git(seed, "fetch", "-q", "origin")
check("ไม่มี commit ใหม่", git(seed, "rev-parse", f"origin/{branch}") == before)
check("ใบที่ไม่มีที่ไหนเลย → ❌ บอกให้ save ก่อน",
      ac.publish_design_contract("CIR-99").startswith("❌"))

print("== 6b. branch เก่าของการ์ดที่ไม่มีไฟล์ (รอบก่อนย้าย) ต้องไม่บังสำเนาบน main ==")
# branch ที่แตกจาก commit แรกของ main (ก่อนมี .olympus/contracts) และยังนำหน้า main อยู่ 1 commit
first = git(seed, "rev-list", "--max-parents=0", "main")
git(seed, "checkout", "-q", "-b", "feature/CIR-7-hephaestus-manual_old", first)
io.open(os.path.join(seed, "old.py"), "w", encoding="utf-8").write("OLD = 1" + chr(10))
git(seed, "add", "old.py")
git(seed, "commit", "-q", "-m", "CIR-7: an old round from before the move")
git(seed, "push", "-q", "origin", "feature/CIR-7-hephaestus-manual_old")
git(seed, "checkout", "-q", "main")
cs._FROM_GIT_CACHE.clear()
cs._LAST_FETCH.clear()
got = cs.contract_from_git("CIR-7")
check("branch เก่านำหน้า main แต่ไม่มีไฟล์ → ถอยไปอ่าน main (ได้ v2)",
      (got or {}).get("summary") == "answer check v2", got)

print("== 7. compat gate รับ priors แบบ mapping (Themis) เท่ากับแบบ dir (Prometheus) ==")
from core.contract_compat import load_prior_contracts  # noqa: E402

priors = load_prior_contracts({"CIR-3": {"endpoints": []}, "CIR-9": {"endpoints": []},
                               "OTH-1": {"endpoints": []}}, "CIR-7")
check("mapping: เฉพาะโปรเจกต์เดียวกันและเลขต่ำกว่า", [p.get("ticket") for p in priors] == ["CIR-3"], priors)

print("== 8. an abandoned branch older than main's copy is not the card's design (ONODE-53) ==")
_g = cs._git
_times = {}
cs._git = lambda ws, cmd, timeout=120: next((v for k, v in _times.items() if k in cmd), "")
try:
    _times.update({"origin/feature/X-hephaestus-old": "100", "origin/main": "200"})
    check("main changed the file after the branch did -> main's copy", not cs._branch_copy_is_newer("ws", "feature/X-hephaestus-old", "main", "f"))
    _times.update({"origin/feature/X-hephaestus-old": "300"})
    check("the branch changed it later -> the branch's copy", cs._branch_copy_is_newer("ws", "feature/X-hephaestus-old", "main", "f"))
    _times.clear()
    check("dates unknown -> the branch, as before", cs._branch_copy_is_newer("ws", "b", "main", "f"))
finally:
    cs._git = _g

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
