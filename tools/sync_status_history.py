"""Sync Jira issue changelog (status transitions) into jira_status_history.

เติมข้อมูลให้คำถาม effort เชิงเวลา: cycle time, time-in-status, velocity
ไม่ใช้ LLM — ดึง changelog ตรงจาก Jira REST API แล้วเขียน Postgres
Idempotent: ลบ transition เดิมของ issue ก่อน insert ใหม่ทุกครั้ง

รัน:  python -m tools.sync_status_history            (ทุก issue ใน jira_knowledge)
      python -m tools.sync_status_history SCRUM-30   (เฉพาะใบเดียว)
"""
import core.network_fix  # noqa: F401
import logging
import sys

import requests
from sqlalchemy import create_engine, text

from core.config import settings

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s: %(message)s')
logger = logging.getLogger("SyncStatusHistory")

VIEW_DDL = """
CREATE OR REPLACE VIEW ticket_cycle_times AS
SELECT h.issue_key,
       k.summary,
       k.story_point,
       MIN(h.changed_at) FILTER (WHERE h.new_value = 'In Progress') AS started_at,
       MAX(h.changed_at) FILTER (WHERE h.new_value = 'Done')        AS done_at,
       ROUND((EXTRACT(EPOCH FROM (
           MAX(h.changed_at) FILTER (WHERE h.new_value = 'Done')
         - MIN(h.changed_at) FILTER (WHERE h.new_value = 'In Progress')
       )) / 86400.0)::numeric, 2) AS cycle_days
FROM jira_status_history h
JOIN jira_knowledge k ON k.issue_key = h.issue_key
WHERE h.field_changed = 'status'
GROUP BY h.issue_key, k.summary, k.story_point
"""


def fetch_status_changelog(issue_key: str) -> list:
    """ดึง status transitions ของ issue เดียว (จัดการ pagination ให้)"""
    auth = (settings.JIRA_EMAIL, settings.JIRA_API_TOKEN)
    url = f"{settings.JIRA_URL}/rest/api/3/issue/{issue_key}/changelog"
    rows, start = [], 0
    while True:
        r = requests.get(url, auth=auth, timeout=30,
                         params={"startAt": start, "maxResults": 100})
        r.raise_for_status()
        data = r.json()
        for entry in data.get("values", []):
            for item in entry.get("items", []):
                if item.get("field") == "status":
                    rows.append({
                        "issue_key": issue_key,
                        "field_changed": "status",
                        "old_value": item.get("fromString"),
                        "new_value": item.get("toString"),
                        "changed_at": entry["created"],
                        "changed_by": (entry.get("author") or {}).get("displayName"),
                    })
        start += len(data.get("values", []))
        if data.get("isLast", True) or not data.get("values"):
            break
    return rows


def sync_status_history(issue_keys: list = None) -> dict:
    engine = create_engine(settings.DATABASE_URI)

    if not issue_keys:
        with engine.connect() as conn:
            issue_keys = [r[0] for r in conn.execute(text("SELECT issue_key FROM jira_knowledge ORDER BY issue_key"))]

    total_rows, failed = 0, []
    with engine.begin() as conn:
        for key in issue_keys:
            try:
                rows = fetch_status_changelog(key)
            except Exception as e:
                logger.warning(f"⚠️ {key}: changelog fetch failed — {e}")
                failed.append(key)
                continue
            conn.execute(text(
                "DELETE FROM jira_status_history WHERE issue_key = :k AND field_changed = 'status'"),
                {"k": key})
            for row in rows:
                conn.execute(text("""
                    INSERT INTO jira_status_history
                        (issue_key, field_changed, old_value, new_value, changed_at, changed_by)
                    VALUES (:issue_key, :field_changed, :old_value, :new_value,
                            CAST(:changed_at AS timestamptz), :changed_by)
                """), row)
            total_rows += len(rows)
            logger.info(f"🕐 {key}: {len(rows)} status transitions")
        conn.execute(text(VIEW_DDL))

    logger.info(f"✅ Synced {total_rows} transitions for {len(issue_keys) - len(failed)} issues "
                f"(view ticket_cycle_times refreshed)")
    return {"success": True, "issues": len(issue_keys) - len(failed),
            "transitions": total_rows, "failed": failed}


if __name__ == "__main__":
    keys = sys.argv[1:] or None
    result = sync_status_history(keys)
    print(result)
    sys.exit(0 if result.get("success") else 1)
