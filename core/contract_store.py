"""ที่เดียวที่รู้ว่า design contract ของการ์ดใบหนึ่งอยู่ไฟล์ไหน

**ทำไมต้องรวมมาไว้ที่เดียว (30 ต.ค. 2026)**
วัดได้ 7 ที่ที่คำนวณ path นี้เองแยกกัน — `agents/prometheus`, `agents/athena`, `agents/artemis`,
`core/schema_gate.py`, `core/tools/apollo_client.py`, `core/tools/file_ops.py`, `tools/blast_radius.py`
และหกในเจ็ดเขียน `os.path.join(settings.BASE_WORKSPACE_DIR, "design_contracts", ...)` ซ้ำคำต่อคำ
ส่วน artemis คำนวณจาก `dirname(workspace)` ซึ่งเป็นสูตรคนละสูตรที่บังเอิญได้คำตอบเดียวกัน
**ตอนนี้** เท่านั้น — ความจริงชนิดเดียวกันอยู่เจ็ดที่ แล้วที่เจ็ดจะไม่ตาม ดู [[feedback-second-list-drift]]
(เพิ่งเสียเวลาไปกับตระกูลเดียวกันนี้ตอน `.env` มี 10 คนหา และ worktree อ่านของเก่าสามเดือนเงียบๆ)

**ยังไม่ได้ย้ายที่อยู่** ฟังก์ชันพวกนี้คืน path เดิมเป๊ะ ไฟล์นี้มีไว้เพื่อให้การย้ายเป็นการแก้
ที่เดียว ไม่ใช่เจ็ดที่ · ปลายทางที่คุยกันไว้คือ contract ควรเดินไปกับโค้ดที่มันอธิบาย (ใน repo
ปลายทาง diff ของ spec จะโผล่ใน PR เดียวกับโค้ด) แต่ยังไม่ตัดสินว่าเป็น `.olympus/contracts/<KEY>.json`
หรือ layout ของ GitHub Spec Kit (`specs/<NNN-slug>/spec.md`) — เลือกผิดคือย้ายสองรอบ
ประวัติของไฟล์เริ่มนับแล้ว (git ใน `design_contracts` เอง 30 ต.ค.) จึงไม่ต้องรอผลการตัดสินนั้น
"""
import os

from core.config import settings

# ชื่อโฟลเดอร์เดิม เก็บเป็นค่าคงที่เพื่อให้การย้ายแก้ที่บรรทัดนี้
_LEGACY_DIRNAME = "design_contracts"


def contract_dir() -> str:
    """โฟลเดอร์ที่เก็บ contract ทุกใบ

    อ่าน `settings.BASE_WORKSPACE_DIR` ตอนเรียก ไม่ใช่ตอน import — เทสหลายตัวสลับ
    BASE_WORKSPACE_DIR เป็น tmpdir แล้วคาดว่า path จะตามไปด้วย (`evals/test_early_blast.py`,
    `evals/test_retired_declarations.py`) ค่าคงที่ระดับโมดูลจะค้างค่าตอน import แล้วเทสจะ
    อ่านโฟลเดอร์จริงของเครื่องโดยไม่มีใครรู้
    """
    return os.path.join(settings.BASE_WORKSPACE_DIR, _LEGACY_DIRNAME)


def contract_path(issue_key: str) -> str:
    """path ของ contract ใบหนึ่ง — รับ 'PLRS-50' หรือ 'plrs-50-design' ก็ได้"""
    key = (issue_key or "").strip().upper().replace("-DESIGN", "")
    return os.path.join(contract_dir(), f"{key}.json")


def contract_md_path(issue_key: str) -> str:
    """คู่ .md ที่เขียนไว้ให้คนอ่าน (ไม่ใช่ตัวที่ agent อ่าน)"""
    return contract_path(issue_key)[:-len(".json")] + ".md"


def contract_dir_for(workspace: str) -> str:
    """โฟลเดอร์ contract ที่เป็น "พี่น้อง" ของ workspace ที่ส่งมา

    **นี่ไม่ใช่สำเนาของ `contract_dir()`** — มันรับ input คนละตัว Artemis กับ Athena รู้แค่
    workspace ที่ถูกสั่งให้ทำงาน (ของ Artemis เป็น **พารามิเตอร์** ไม่ใช่ค่าใน settings) แล้ว
    contract วางเป็นพี่น้องของ workspace นั้น · วันนี้สองสูตรได้คำตอบเดียวกันเพราะ
    AGENT_WORKSPACE = <BASE_WORKSPACE_DIR>/<Repo>_<Agent> พอดี แต่ `evals/test_retired_declarations.py`
    สร้าง layout นี้ใน tmpdir โดยไม่แตะ BASE_WORKSPACE_DIR เลย — ถ้าบังคับให้ใช้สูตรเดียว
    เทสนั้นจะไปอ่านโฟลเดอร์จริงของเครื่องเงียบๆ แล้วยังเขียวอยู่
    """
    return os.path.join(os.path.dirname(workspace), _LEGACY_DIRNAME)


def contract_path_for(workspace: str, issue_key: str) -> str:
    key = (issue_key or "").strip().upper().replace("-DESIGN", "")
    return os.path.join(contract_dir_for(workspace), f"{key}.json")
