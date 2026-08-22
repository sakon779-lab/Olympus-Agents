# -*- coding: utf-8 -*-
"""SCRUM-51: เติมเลขบรรทัดให้ CodeNode ที่ sync ก่อนยุคเก็บ lineno — โดยไม่ re-sync

ทำไมไม่ re-sync ทั้งกราฟ: re-sync = จ่าย DeepSeek สรุปใหม่ + embed ใหม่ทั้งชุด ทั้งที่สิ่งเดียว
ที่ขาดคือเลขบรรทัด ซึ่งได้จากการ parse ไฟล์เฉยๆ (AST/regex ในเครื่อง ฟรี) — สคริปต์นี้:
  1. ไล่ file_path ที่มีจริงในกราฟ
  2. parse ไฟล์ด้วยตัวสกัดเดียวกับ ingester (ได้ lineno/end_lineno มาพร้อม node_id เดิมเป๊ะ)
  3. SET เฉพาะสองพร็อพนั้น — ไม่แตะ summary/embedding/เส้นใดๆ
ไฟล์ที่หายไปแล้ว (ย้าย/ลบ) ข้ามและรายงาน — node พวกนั้นคืน path เฉยๆ ต่อไป (ซื่อสัตย์กว่าเดา)

รัน: python -m tools.backfill_line_numbers            (ทั้งกราฟ)
     python -m tools.backfill_line_numbers --prefix D:\\Project\\Claude_Project\\Roomatch
"""
import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

if not getattr(settings, "CURRENT_AGENT_NAME", None):
    settings.CURRENT_AGENT_NAME = "Apollo"

from neo4j import GraphDatabase

from tools.sync_code_pipeline import _node_id_for, parse_file

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s: %(message)s")
logger = logging.getLogger("BackfillLineno")


def backfill(prefix: str = "") -> dict:
    stats = {"files": 0, "missing_files": 0, "nodes_set": 0, "nodes_unmatched": 0}
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            paths = [r["fp"] for r in session.run(
                "MATCH (c:CodeNode) WHERE c.lineno IS NULL AND c.file_path IS NOT NULL "
                "AND ($prefix = '' OR c.file_path STARTS WITH $prefix) "
                "RETURN DISTINCT c.file_path AS fp", prefix=prefix)]
            logger.info(f"📂 {len(paths)} file(s) hold nodes without line numbers")

            for fp in paths:
                if not os.path.exists(fp):
                    stats["missing_files"] += 1
                    logger.warning(f"⏭️  file gone, nodes keep bare-path refs: {fp}")
                    continue
                stats["files"] += 1
                # epic_key ไม่มีผลกับ lineno — ใส่ค่า dummy ให้ parser เดินได้
                entries = parse_file(fp, "BACKFILL")
                updates = [{"node_id": _node_id_for(e), "lineno": e["lineno"],
                            "end_lineno": e["end_lineno"]}
                           for e in entries if e.get("lineno")]
                if not updates:
                    continue
                result = session.run(
                    "UNWIND $rows AS row "
                    "MATCH (c:CodeNode {node_id: row.node_id}) "
                    "SET c.lineno = row.lineno, c.end_lineno = row.end_lineno "
                    "RETURN count(c) AS n", rows=updates).single()
                matched = result["n"]
                stats["nodes_set"] += matched
                stats["nodes_unmatched"] += len(updates) - matched

            remaining = session.run(
                "MATCH (c:CodeNode) WHERE c.lineno IS NULL RETURN count(c) AS n"
            ).single()["n"]
            stats["still_without_lineno"] = remaining
    finally:
        driver.close()
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prefix", default="", help="จำกัดเฉพาะไฟล์ใต้ path นี้")
    args = parser.parse_args()
    out = backfill(args.prefix)
    logger.info(f"✅ done: {out}")
