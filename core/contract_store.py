"""ที่เดียวที่รู้ว่า design contract ของการ์ดใบหนึ่งอยู่ที่ไหน

**ย้ายแล้ว 1 พ.ย. 2026 — contract อยู่ใน repo ของโปรเจกต์** ที่ `.olympus/contracts/<KEY>.json`
(+ `<KEY>.md` ให้คนอ่าน) ข้างๆ `gates.json` / `project.json` ที่ repo ใช้ประกาศตัวเองอยู่แล้ว
คำตัดสินของ user: "ไม่ใช่หน้าที่ของ repo Olympus" — spec ของโค้ดเดินไปกับโค้ด และ diff ของ spec
โผล่ใน PR เดียวกับโค้ด (ทิศที่จดไว้ที่นี่ตั้งแต่ 30 ต.ค.) ก่อนหน้านี้ 50 ใบอยู่ใน
`D:\\WorkSpace\\design_contracts` (มี git ของตัวเอง) — ย้ายเข้า repo แต่ละโปรเจกต์แล้ว โฟลเดอร์เดิม
เหลือเป็นบันทึก ไม่มีใครอ่านอีก

**ใครเห็นสำเนาไหน** (ไม่ใช่ทุกคนมี clone ของ dev repo)
- **Prometheus (ผู้เขียน)** — working tree ของ clone ตัวเอง checkout บน branch ที่ Hephaestus จะ
  resume: `feature/<KEY>-hephaestus-*` ที่ใหม่สุดและยังนำหน้า main, ไม่มีก็ `feature/<KEY>-hephaestus-design`
  จาก origin/main (`git_setup_workspace` ตัวเดียวกับ Hephaestus) → `save` เขียนไฟล์, `publish`
  commit+push **ก่อน** ลง KB — ไม่มีอะไรถึง KB โดยไม่อยู่บน git
- **Hephaestus** — branch เดียวกัน (resume หยิบให้เอง) ไฟล์จึงอยู่ใน workspace ของมัน
  `contract_path(key)` = `<AGENT_WORKSPACE>/.olympus/contracts/<KEY>.json` สำหรับสองตัวนี้
- **Themis / Apollo / daemon / Athena / Artemis** (ไม่มี clone หรืออยู่ repo QA) — อ่านผ่าน git ของ clone
  ฝั่ง Prometheus ด้วย `git fetch` + `git show` เท่านั้น **ไม่แตะ working tree** (ปลอดภัยแม้ Prometheus
  กำลังรัน): `contract_from_git(key)` = สำเนาล่าสุด (branch ของการ์ด ไม่มีก็ main) ·
  `delivered_contracts(scope)` = ทุกใบบน origin/main (= ส่งมอบแล้ว) ซึ่งด่าน compat ทั้งสองฝั่ง
  (Prometheus save / Themis review) ใช้ชุดเดียวกันโดยสร้าง
- **KB row `<KEY>-DESIGN`** ยังเป็นสำเนาที่ agent ถามผ่าน ask_apollo — `apollo_client.contract_copies`
  เทียบ git ↔ KB และ `tools/check_contract_drift.py` กวาดทุกใบ; git ชนะเสมอ

ทางอ่านในไฟล์นี้**ไม่ clone ให้** — read path ที่ clone คือ write path แอบแฝง — clone ของ Prometheus
ไม่มี = คืน None/[] พร้อม warning แล้วด่านปลายทาง fail-open ตามแบบของมันเอง

ที่อยู่ของ clone ถามจาก `settings.workspace_for(agent, key)` ซึ่งเป็นกฎเดียวกับ `AGENT_WORKSPACE`
ไม่ได้ประกอบ path เอง ดู [[feedback-second-list-drift]]
"""
import json
import logging
import os
import re
import time

from core.config import settings

logger = logging.getLogger("ContractStore")

WRITER_AGENT = "Prometheus"           # clone ของใครที่คนอื่นอ่านผ่าน git
DESIGN_BRANCH_AGENT = "hephaestus"    # ชื่อ agent ในชื่อ branch — Hephaestus resume branch นี้ได้
DESIGN_JOB_ID = "design"
_SUBDIR = (".olympus", "contracts")
_CACHE_TTL = 60   # วินาที — ภายในรอบเดียวของ agent ไม่มีอะไรใหม่ให้ fetch ซ้ำ

_FROM_GIT_CACHE = {}    # (workspace, key) -> (ts, contract-or-None)
_DELIVERED_CACHE = {}   # (workspace, base) -> (ts, sha, list)
_LAST_FETCH = {}        # (workspace, base) -> ts


def _key(issue_key) -> str:
    return (issue_key or "").strip().upper().replace("-DESIGN", "")


def _scope_key(scope) -> str:
    """'PLRS' / 'PLRS-50' / '' → a key the repo router understands ('' = the default repo)."""
    s = _key(scope)
    return s if ("-" in s or not s) else s + "-0"


# ─────────────────────────────────────────────────────────────── paths inside a checkout
def contract_dir_in(workspace: str) -> str:
    """`<workspace>/.olympus/contracts` — the folder inside ANY checkout of a project repo."""
    return os.path.join(workspace, *_SUBDIR)


def contract_dir() -> str:
    """The folder inside the CURRENT agent's own checkout (Prometheus writing, Hephaestus
    reading its branch). Read at call time, not import time — evals swap the workspace."""
    return contract_dir_in(settings.AGENT_WORKSPACE)


def contract_path(issue_key: str) -> str:
    """path ของ contract ใบหนึ่งใน checkout ของ agent ปัจจุบัน — รับ 'PLRS-50' หรือ 'plrs-50-design' ก็ได้"""
    return os.path.join(contract_dir(), f"{_key(issue_key)}.json")


def contract_md_path(issue_key: str) -> str:
    """คู่ .md ที่เขียนไว้ให้คนอ่าน (ไม่ใช่ตัวที่ agent อ่าน)"""
    return contract_path(issue_key)[:-len(".json")] + ".md"


def contract_path_in(workspace: str, issue_key: str) -> str:
    return os.path.join(contract_dir_in(workspace), f"{_key(issue_key)}.json")


def contract_dir_rel() -> str:
    """repo-relative posix path of the contracts folder (no trailing slash)."""
    return "/".join(_SUBDIR)


def contract_rel(issue_key: str) -> str:
    """repo-relative posix path — the form `git show <ref>:<path>` wants."""
    return "/".join((*_SUBDIR, f"{_key(issue_key)}.json"))


def design_branch(issue_key: str) -> str:
    """The branch a fresh design lands on. Named with Hephaestus's agent tag ON PURPOSE: his
    git_setup_workspace resumes the newest `feature/<KEY>-hephaestus-*` still ahead of main, so
    the contract commit is already on the branch his code will be written on."""
    return f"feature/{_key(issue_key)}-{DESIGN_BRANCH_AGENT}-{DESIGN_JOB_ID}"


# ─────────────────────────────────────────────────────────────── the writer's clone
def writer_workspace(scope) -> str:
    """Prometheus's clone of the project that `scope` (a key, a prefix or '') routes to."""
    return settings.workspace_for(WRITER_AGENT, _scope_key(scope))


def project_prefixes() -> list:
    """Every project .env registers (DEV_REPO_URL_<PREFIX>) plus '' for the default repo
    (DEV_REPO_URL) — the default has no prefix of its own, so a sweep must name it explicitly."""
    from core.config import ENV_FILE
    names = {k for k in os.environ if k.startswith("DEV_REPO_URL_")}
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*(DEV_REPO_URL_[A-Z0-9]+)\s*=", line)
                if m:
                    names.add(m.group(1))
    except OSError:
        pass
    return sorted(n[len("DEV_REPO_URL_"):] for n in names) + [""]


def _git(workspace: str, cmd: str, timeout: int = 120) -> str:
    from core.tools.git_ops import run_git_cmd
    return str(run_git_cmd(cmd, cwd=workspace, timeout=timeout, check=False) or "")


def _branch_copy_is_newer(ws: str, branch: str, base_branch: str, rel: str) -> bool:
    """Is the branch's last change to `rel` newer than main's? (ONODE-53, 9 Nov 2026: PR #72's
    abandoned branch stayed 2 commits ahead of main carrying the OLD mockup; after the revised one
    merged via PR #74, every reader still took the branch "as the card's in-flight copy" and the
    design review compared the app against a picture the person had already overruled.) Unknown
    dates = the branch wins, as before."""
    def _ct(ref):
        out = _git(ws, f'git log -1 --format=%ct "{ref}" -- "{rel}"').strip()
        return int(out) if out.isdigit() else None
    b, m = _ct(f"origin/{branch}"), _ct(f"origin/{base_branch}")
    return b is None or m is None or b >= m


def _has_clone(workspace: str, what: str) -> bool:
    if os.path.isdir(os.path.join(workspace, ".git")):
        return True
    logger.warning(f"{what}: no clone of the project at {workspace} — nothing to read "
                   f"(run Prometheus once for that project, or git clone it there)")
    return False


def _fetch_base(workspace: str, base_branch: str) -> None:
    now = time.time()
    if now - _LAST_FETCH.get((workspace, base_branch), 0) < _CACHE_TTL:
        return
    _git(workspace, f"git fetch --quiet origin {base_branch}")
    _LAST_FETCH[(workspace, base_branch)] = now


def _load(text: str, what: str):
    if not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError as e:
        logger.warning(f"{what}: not valid JSON ({e})")
        return None
    return data if isinstance(data, dict) else None


# ─────────────────────────────────────────────────────────────── reads through git
def forget(issue_key: str) -> None:
    """Drop the cached git copy of a card's contract — called right after it is published, so a
    reader in the same process (the chain) sees the new one, its `app` included, at once."""
    key = _key(issue_key)
    for k in [k for k in _FROM_GIT_CACHE if k[1] == key]:
        _FROM_GIT_CACHE.pop(k, None)


def contract_from_git(issue_key: str, base_branch: str = "main"):
    """dict or None — the NEWEST copy on the project's git: the card's in-flight branch
    (feature/<KEY>-hephaestus-*, ahead of main) when there is one, else origin/main.

    fetch + show only. Cached for a minute per key: an agent round that asks the same question
    five times in a row does not need five network round trips."""
    key = _key(issue_key)
    if not key:
        return None
    ws = writer_workspace(key)
    hit = _FROM_GIT_CACHE.get((ws, key))
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    if not _has_clone(ws, f"contract_from_git({key})"):
        return None
    from core.tools.git_ops import _resumable_branch
    _fetch_base(ws, base_branch)
    branch = _resumable_branch(ws, key, DESIGN_BRANCH_AGENT, base_branch)
    data = None
    if branch and _branch_copy_is_newer(ws, branch, base_branch, contract_rel(key)):
        data = _load(_git(ws, f'git show "origin/{branch}:{contract_rel(key)}"'),
                     f"origin/{branch}:{contract_rel(key)}")
    if data is None:
        # No copy on the card's branch — or the branch is an OLD round that predates the move
        # (SCRUM-37 has eleven of those ahead of main, none carrying the file) — so main's copy
        # is the newest there is. Found by the first drift sweep after the migration: 3 contracts
        # that sat on main were reported "missing from git" because their stale branches won.
        data = _load(_git(ws, f'git show "origin/{base_branch}:{contract_rel(key)}"'),
                     f"origin/{base_branch}:{contract_rel(key)}")
    _FROM_GIT_CACHE[(ws, key)] = (time.time(), data)
    return data


def ui_mockup_from_git(issue_key: str, base_branch: str = "main"):
    """The card's `<KEY>.ui.html` (Iris's mockup) from the same place contract_from_git reads the
    contract — the card's branch, else main; None when absent. fetch + show, no working tree."""
    key = _key(issue_key)
    if not key:
        return None
    ws = writer_workspace(key)
    if not _has_clone(ws, f"ui_mockup_from_git({key})"):
        return None
    from core.tools.git_ops import _resumable_branch
    rel = f"{contract_dir_rel()}/{key}.ui.html"
    _fetch_base(ws, base_branch)
    branch = _resumable_branch(ws, key, DESIGN_BRANCH_AGENT, base_branch)
    if branch and not _branch_copy_is_newer(ws, branch, base_branch, rel):
        branch = None
    for ref in ([f"origin/{branch}"] if branch else []) + [f"origin/{base_branch}"]:
        html = _git(ws, f'git show "{ref}:{rel}"')
        if html and not html.startswith("fatal:") and "<" in html:
            return html
    return None


def delivered_contracts(scope, base_branch: str = "main") -> list:
    """[(KEY, contract, committed_at), …] newest-first — every contract on the project's
    origin/main, i.e. the designs that already SHIP. `scope` is a key, a prefix or '' (default
    repo). Cached per origin/main sha, so repeated calls in one process cost one fetch."""
    ws = writer_workspace(scope)
    if not _has_clone(ws, f"delivered_contracts({scope!r})"):
        return []
    _fetch_base(ws, base_branch)
    sha = _git(ws, f"git rev-parse origin/{base_branch}").strip()
    hit = _DELIVERED_CACHE.get((ws, base_branch))
    if hit and hit[1] == sha and time.time() - hit[0] < 3600:
        return list(hit[2])
    folder = "/".join(_SUBDIR) + "/"
    listing = _git(ws, f'git ls-tree --name-only "origin/{base_branch}" "{folder}"')
    out = []
    for line in listing.splitlines():
        rel = line.strip()
        if not rel.endswith(".json"):
            continue
        key = os.path.basename(rel)[:-5].upper()
        data = _load(_git(ws, f'git show "origin/{base_branch}:{rel}"'), f"origin/{base_branch}:{rel}")
        if data is None:
            continue
        ts = _git(ws, f'git log -1 --format=%ct "origin/{base_branch}" -- "{rel}"').strip()
        out.append((key, data, int(ts) if ts.isdigit() else 0))
    out.sort(key=lambda e: (-e[2], e[0]))
    _DELIVERED_CACHE[(ws, base_branch)] = (time.time(), sha, out)
    return list(out)
