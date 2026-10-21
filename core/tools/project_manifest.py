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


def load_manifest(workspace: str) -> dict:
    """manifest ของ repo, {} เมื่อไม่ประกาศ, raise ValueError เมื่อไฟล์อ่านไม่ออก"""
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
    return data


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
