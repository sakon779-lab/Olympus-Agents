"""สิ่งที่ repo ปลายทางบอกเกี่ยวกับตัวเอง — Olympus อ่านแทนที่จะเดาหรือ hardcode

ทำไมต้องมี (21 ต.ค. 2026): รายชื่อปลายทาง deploy ของทุกโปรเจกต์ hardcode อยู่ใน
`agents/hermes/agent.py::_DEPLOY_TARGETS` แปลว่า **เพิ่มโปรเจกต์ใหม่ต้องไปแก้โค้ดของ Olympus**
ซึ่งผิดทิศ — โปรเจกต์เป็นฝ่ายรู้ว่าตัวเอง build ยังไง ฟัง port ไหน health check ที่ path อะไร
ไม่ใช่ Olympus และเมื่อไม่มีใครถือหน้าที่เตรียมของพวกนี้ มันก็ไม่เกิด: PLRS เคยไม่มี harness
ของ Artemis จน robot fail (บันทึกไว้ ก.ค. 2026) และ SOB2 วันนี้ยังไม่มีอะไรให้ deploy เลย

หลักเดียวกับ `.olympus/gates.json` (afa88c5) ที่ได้ผลมาแล้ว: **repo ประกาศ Olympus เชื่อฟัง**

    {"deploy": {
       "project":     "sob2_qa",                  ชื่อ docker compose project
       "compose":     "docker-compose.qa.yml",    path จาก root ของ repo
       "url":         "http://localhost:8005",    base URL ที่มองจาก host
       "health_path": "/health",                  ต่อท้าย url แล้วต้องได้ 2xx
       "mock_url":    ""                          MockServer ถ้ามี (ว่าง = ข้าม)
     }}

ทำไมแยกจาก gates.json แทนที่จะยัดรวมไฟล์เดียว: สองไฟล์ถือข้อมูล **คนละชนิด** — gates คือ
"คำสั่งที่ต้อง exit 0" ส่วนนี่คือ "ตัวตนของแอปตอนรัน" การรวมกันจะทำให้ไฟล์ที่ repo ต้องแก้ตอน
เพิ่มเทสต์ กับตอนเปลี่ยน port เป็นไฟล์เดียวกันโดยไม่มีเหตุผล · ที่ต้องกันจริงคือ **ข้อมูลชนิด
เดียวกันอยู่สองที่** ซึ่งไม่ใช่กรณีนี้ (บทเรียน _INDENT_SCOPED_SUFFIXES / --recent)

ลำดับความสำคัญที่ผู้เรียกต้องใช้: **env override > project.json > ค่า hardcode เดิม**
- env ชนะเสมอ เพราะคนคุมเครื่องต้องมีทางสั่งทับโดยไม่ต้องแก้รีโปคนอื่น
- project.json ชนะ hardcode เพราะรีโปรู้จักตัวเองดีกว่าตารางใน Olympus
- hardcode ยังอยู่ เพื่อให้ payment/PLRS ที่ยังไม่มี manifest ทำงานเหมือนเดิมทุกประการ

ไฟล์เสีย = ดังทันที (เหมือน load_gates) ไม่ใช่เงียบแล้วตกไปใช้ค่าเดิม เพราะ manifest ที่อ่าน
ไม่ออกแล้วถูกข้ามเงียบๆ คือบั๊กชนิดเดียวกับที่ไฟล์นี้ถูกสร้างมาแก้
"""
import json
import os

MANIFEST_FILE = os.path.join(".olympus", "project.json")
_DEPLOY_KEYS = ("project", "compose", "url", "health_path", "mock_url")


def load_manifest(workspace: str, issue_key: str = None) -> dict:
    """manifest ของ repo, {} เมื่อไม่ประกาศ, raise ValueError เมื่อไฟล์อ่านไม่ออก

    A repo with several apps (`"apps"`) answers as the CARD's app: see for_card. The card is
    `issue_key`, else the run's context (core.agent_context) — every existing reader of a key
    (stack, toolchain, qa, deploy, ci, testing, security) becomes app-aware without changing."""
    path = os.path.join(workspace or "", MANIFEST_FILE)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"{MANIFEST_FILE} is unreadable: {e}")
    if not isinstance(data, dict):
        raise ValueError(f"{MANIFEST_FILE}: top level must be an object")
    return for_card(data, issue_key)


# ── Several apps in one repo (monorepo) ────────────────────────────────────────────────────────
#   "apps": {
#     "api":    {"root": ".",       "stack": {"app": "node-ts",      "e2e": "playwright"}},
#     "mobile": {"root": "mobile/", "stack": {"app": "react-native", "e2e": "maestro"},
#                "toolchain": {...}, "qa": {"service": "node_demo_mobile"}, "deploy": {...}}
#   },
#   "default_app": "api"
# An app entry is a PARTIAL manifest laid over the top level (one level deep: an object key
# merges, anything else replaces). The card's app is the design contract's `app` field — the
# designer chooses it from this list; before a contract exists the default app answers.

def app_names(data: dict) -> list:
    apps = data.get("apps")
    if apps is None:
        return []
    if not isinstance(apps, dict) or not apps or not all(isinstance(v, dict) for v in apps.values()):
        raise ValueError(f"{MANIFEST_FILE}: \"apps\" must be an object of app objects")
    return list(apps)


def _card_app(data: dict, issue_key: str) -> str:
    names = app_names(data)
    default = data.get("default_app") or names[0]
    if default not in names:
        raise ValueError(f"{MANIFEST_FILE}: default_app {default!r} is not one of {names}")
    chosen = None
    if issue_key:
        try:
            from core.contract_store import contract_from_git
            chosen = (contract_from_git(issue_key) or {}).get("app")
        except Exception:  # noqa: BLE001 — no readable contract yet = the default app
            chosen = None
    if chosen and chosen not in names:
        raise ValueError(f"{issue_key}: the contract's app {chosen!r} is not one of {names} "
                         f"declared in {MANIFEST_FILE}")
    return chosen or default


def for_card(data: dict, issue_key: str = None) -> dict:
    """`data` as seen by one card: unchanged without `apps`, else the card's app laid over it."""
    if not isinstance(data, dict) or "apps" not in data:
        return data
    if issue_key is None:
        try:
            from core.agent_context import get_issue_key
            issue_key = get_issue_key()
        except Exception:  # noqa: BLE001
            issue_key = None
    name = _card_app(data, issue_key)
    merged = {k: v for k, v in data.items() if k not in ("apps", "default_app")}
    for k, v in data["apps"][name].items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = {**merged[k], **v}
        else:
            merged[k] = v
    merged["app"] = name
    merged["apps_declared"] = app_names(data)
    # where each app lives — a reader that holds a PATH (a lockfile, a changed file) asks
    # app_of_path which app it belongs to (OLY-49: mobile/package-lock.json is not the api's)
    merged["apps_roots"] = {n: str(a.get("root") or ".") for n, a in data["apps"].items()}
    # the app the card's QA URL actually serves: an app entry that declares no URL of its own
    # inherits the top level's, which is the default app's (ONODE's mobile app has only
    # deploy.android, so a mobile card's red team still attacks the api at :8016)
    own = data["apps"][name]
    declares_url = (isinstance(own.get("deploy"), dict) and own["deploy"].get("url")) \
        or (isinstance(own.get("security"), dict) and own["security"].get("targets")) \
        or (isinstance(own.get("environments"), dict) and own["environments"].get("security"))
    merged["target_app"] = name if declares_url else (data.get("default_app") or app_names(data)[0])
    return merged


def app_of_path(path: str, roots: dict) -> str:
    """The app whose `root` holds `path` (repo-relative) — the longest root wins, "." holds
    everything. None when no root holds it or no apps are declared."""
    p = str(path or "").replace("\\", "/")
    p = p[2:] if p.startswith("./") else p
    best, best_len = None, -1
    for name, root in (roots or {}).items():
        r = str(root or ".").replace("\\", "/").strip()
        r = "" if r in (".", "./", "/") else (r[2:] if r.startswith("./") else r).rstrip("/") + "/"
        if (r == "" or p.startswith(r)) and len(r) > best_len:
            best, best_len = name, len(r)
    return best


def deploy_overrides(workspace: str) -> dict:
    """เฉพาะคีย์ deploy ที่ repo ประกาศไว้จริง — คีย์ที่ไม่ได้ประกาศจะไม่อยู่ใน dict

    คืนเฉพาะของที่ประกาศ ไม่เติมค่าดีฟอลต์ให้ เพื่อให้ผู้เรียกแยกออกระหว่าง
    "repo บอกว่า mock_url เป็นค่าว่าง" กับ "repo ไม่ได้พูดถึง mock_url เลย"
    """
    dep = load_manifest(workspace).get("deploy")
    if not isinstance(dep, dict):
        return {}
    out = {}
    for k in _DEPLOY_KEYS:
        if k in dep and isinstance(dep[k], str):
            out[k] = dep[k].rstrip("/") if k in ("url", "mock_url") else dep[k]
    return out


def describe(workspace: str) -> str:
    """บรรทัดเดียวสำหรับ log — บอกตรงๆ เมื่อ repo ไม่ได้ประกาศ ไม่ใช่เงียบ"""
    try:
        dep = deploy_overrides(workspace)
    except ValueError as e:
        return f"❌ {e}"
    if not dep:
        return f"({MANIFEST_FILE} ไม่มีหรือไม่มีส่วน deploy — ใช้ค่าจาก env/ตารางเดิม)"
    return f"{MANIFEST_FILE}: " + " ".join(f"{k}={v!r}" for k, v in sorted(dep.items()))
