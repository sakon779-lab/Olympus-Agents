# -*- coding: utf-8 -*-
"""กวาด design contract ทุกใบ: ไฟล์ (ของจริง) ต้องตรงกับ row `<TICKET>-DESIGN` ใน KB (สำเนาที่ agent อ่าน)

**ทำไมต้องมีตัวกวาด ทั้งที่มีด่านตอนอ่านอยู่แล้ว (29 ต.ค. 2026)**
`get_design_contract` รายงานความไม่ตรงแล้วเสิร์ฟไฟล์ให้ — แต่มันรายงาน **เฉพาะตอนมีคนหยิบ
contract ใบนั้น** ใบที่ยังไม่มีใครหยิบจะเงียบไปจนถึงวันที่หยิบ และวันนั้นคือวันที่ agent เริ่ม
ลงมือทำการ์ด ไม่ใช่วันที่เหมาะจะเพิ่งมารู้ว่า spec สองสำเนาไม่ตรงกัน
ดู [[feedback-second-list-drift]] · [[feedback-guard-evaluated-too-late]]

วัดจริงวันเขียน: 49 ใบ publish ครบ 49/49 (Postgres + Neo4j 49 node / 544 chunk + Jira subtask
49/49) แต่ PLRS-50 ไฟล์ถูกแก้หลัง publish 80 นาทีแล้วไม่เคย publish ซ้ำ และสองสำเนา**ขัดกันเรื่อง
พฤติกรรม** ไม่ใช่แค่จัดคำใหม่ (subscribe ซ้ำ: ไฟล์ว่า 409 'Endpoint already registered' /
KB ว่า idempotent 200)

    python -m tools.check_contract_drift                 # กวาดทุกใบ รายงานอย่างเดียว
    python -m tools.check_contract_drift PLRS-50 PLRS-9  # เฉพาะใบที่ระบุ
    python -m tools.check_contract_drift --fix           # publish ใบที่ไม่ตรง ให้ KB ตามไฟล์

exit code แยกสามทาง เพราะ "ตรวจไม่ได้" ไม่ใช่ "เจอของผิด" ([[feedback-crash-looks-like-finding]]):
  0 = ทุกใบตรง · 1 = เจอใบที่ไม่ตรง · 2 = ตรวจไม่ได้ (KB ล่ม / ไม่มีโฟลเดอร์ contract)
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"

# ถ้อยคำนี้คือ contract ของ tool — run_kb_sync เทียบตรงตัว อย่าแก้โดยไม่แก้ที่นั่นด้วย
CLEAN_PHRASE = "contract 0 drift, 0 unpublished, 0 orphan"


def scan(keys=None) -> dict:
    """เทียบทุกใบ คืน {"checked": n, "drift": [...], "unpublished": [...], "orphan": [...]}"""
    from core.tools.apollo_client import DESIGN_CONTRACT_DIR, contract_copies

    if not os.path.isdir(DESIGN_CONTRACT_DIR):
        raise RuntimeError(f"ไม่มีโฟลเดอร์ contract: {DESIGN_CONTRACT_DIR}")

    on_file = sorted(os.path.basename(p)[:-5]
                     for p in glob.glob(os.path.join(DESIGN_CONTRACT_DIR, "*.json")))
    targets = [k.strip().upper().replace("-DESIGN", "") for k in keys] if keys else on_file

    res = {"checked": 0, "drift": [], "unpublished": [], "orphan": []}
    for key in targets:
        on_disk, published, changed = contract_copies(key)
        res["checked"] += 1
        if on_disk is None and published is None:
            res["orphan"].append((key, "ไม่มีทั้งไฟล์และ row ใน KB"))
        elif published is None:
            res["unpublished"].append((key, "มีไฟล์ แต่ไม่เคย publish — agent จะอ่านไม่เจอ"))
        elif on_disk is None:
            # ไฟล์หายแต่ KB ยังมี: ของที่ agent อ่านอยู่ไม่มีต้นฉบับให้ตรวจแล้ว
            res["orphan"].append((key, "มี row ใน KB แต่ไฟล์หาย"))
        elif changed:
            res["drift"].append((key, ", ".join(changed[:6])))

    # row ใน KB ที่ไม่มีไฟล์เลย (ไม่อยู่ในลิสต์ที่กวาดจากดิสก์) — หาได้เฉพาะรอบที่กวาดทั้งชุด
    if not keys:
        from knowledge_base.database import SessionLocal
        from knowledge_base.models import JiraKnowledge
        session = SessionLocal()
        try:
            rows = [r.issue_key[:-7] for r in session.query(JiraKnowledge).filter(
                JiraKnowledge.issue_key.like("%-DESIGN")).all()]
        finally:
            session.close()
        seen = set(on_file)
        for key in sorted(set(rows) - seen):
            res["orphan"].append((key, "มี row ใน KB แต่ไม่มีไฟล์ใน design_contracts/"))
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("keys", nargs="*", help="issue key; ไม่ใส่ = ทุกใบใน design_contracts/")
    ap.add_argument("--fix", action="store_true",
                    help="publish ใบที่ drift/ยังไม่ publish (ไฟล์ชนะ) — orphan แก้เองไม่ได้")
    args = ap.parse_args()

    try:
        res = scan(args.keys or None)
    except Exception as e:                                        # noqa: BLE001
        print(f"⛔ ตรวจไม่ได้: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    for key, why in res["drift"]:
        print(f"  ⚠️ {key}: ไฟล์ไม่ตรงกับ KB — sections: {why}")
    for key, why in res["unpublished"]:
        print(f"  ⚠️ {key}: {why}")
    for key, why in res["orphan"]:
        print(f"  ⚠️ {key}: {why}")

    stale = res["drift"] + res["unpublished"]
    if args.fix and stale:
        from core.tools.apollo_client import publish_design_contract
        print()
        for key, _ in stale:
            out = publish_design_contract(key)
            print(f"  → publish {key}: {out.splitlines()[0]}")
        res = scan(args.keys or None)
        for key, why in res["drift"] + res["unpublished"]:
            print(f"  ⚠️ ยังไม่ตรงหลัง publish — {key}: {why}")
        stale = res["drift"] + res["unpublished"]

    print(f"\nCHECK — ตรวจ {res['checked']} ใบ · contract {len(res['drift'])} drift, "
          f"{len(res['unpublished'])} unpublished, {len(res['orphan'])} orphan")
    return 1 if (stale or res["orphan"]) else 0


if __name__ == "__main__":
    sys.exit(main())
