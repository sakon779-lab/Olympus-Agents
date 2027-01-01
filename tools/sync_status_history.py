"""Sync Jira issue changelog (status transitions) into jira_status_history.

เติมข้อมูลให้คำถาม effort เชิงเวลา: cycle time, time-in-status, velocity (Grafana "Olympus QA Overview",
Apollo's SQL). ไม่ใช้ LLM — ดึง changelog ตรงจาก Jira REST API แล้วเขียน Postgres.
Idempotent: ลบ transition เดิมของ issue ก่อน insert ใหม่ทุกครั้ง

Every KB sync round runs it windowed (1 Jan 2027, OLY-68): only the cards whose status changed since
the step last succeeded (`status CHANGED AFTER -Nh`) — a full pass asks Jira once per card (~700).
Before, nothing ran it: the table held 50 cards of OLY/WM/SCRUM synced by hand in March, and ONODE's
Cycle Time / Velocity panels were empty.

รัน:  python -m tools.sync_status_history --since-hours 2   (cards whose status changed in 2 h — the round)
      python -m tools.sync_status_history --project ONODE   (every ONODE card in jira_knowledge — backfill)
      python -m tools.sync_status_history SCRUM-30          (เฉพาะใบ)
      python -m tools.sync_status_history                   (ทุก issue ใน jira_knowledge)
"""
import core.network_fix  # noqa: F401
import argparse
import logging
import re
import sys

import requests
from sqlalchemy import create_engine, text

from core.config import settings

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s: %(message)s')
logger = logging.getLogger("SyncStatusHistory")

# is_subtask: the card's parent is a card that is not an Epic (a Design / Deploy / Subtask under a
# Story). The dashboard's cycle-time panels count stories, not the subtasks the chain opens and closes
# in minutes. Read from the data, never from a list of type names — every Jira names its types.
# New columns go LAST: CREATE OR REPLACE VIEW may add columns, never reorder them.
VIEW_DDL = """
CREATE OR REPLACE VIEW ticket_cycle_times AS
WITH s AS (
    SELECT issue_key, MIN(changed_at) FILTER (WHERE new_value = 'In Progress') AS started_at
    FROM jira_status_history
    WHERE field_changed = 'status'
    GROUP BY issue_key
)
SELECT s.issue_key,
       k.summary,
       k.story_point,
       s.started_at,
       d.done_at,
       ROUND((EXTRACT(EPOCH FROM (d.done_at - s.started_at)) / 86400.0)::numeric, 2) AS cycle_days,
       k.issue_type,
       EXISTS (SELECT 1 FROM jira_knowledge p
               WHERE p.issue_key = k.parent_key AND p.issue_type IS DISTINCT FROM 'Epic') AS is_subtask
FROM s
JOIN jira_knowledge k ON k.issue_key = s.issue_key
-- the FIRST Done after work started: a card moved between projects (SCRUM -> OLY, 11 Nov 2026) was
-- set back to To Do and Done again in a minute, and "last Done" read a one-day card as 330 days
LEFT JOIN LATERAL (
    SELECT MIN(h.changed_at) AS done_at
    FROM jira_status_history h
    WHERE h.issue_key = s.issue_key AND h.field_changed = 'status' AND h.new_value = 'Done'
      AND (s.started_at IS NULL OR h.changed_at >= s.started_at)
) d ON true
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


CARD_KEY = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")


def changed_keys(hours: int) -> list:
    """Cards whose status changed in the last `hours` (retired projects left out)."""
    from core.tools.jira_ops import search_issue_keys
    return search_issue_keys(f'status CHANGED AFTER "-{int(hours)}h"',
                             what=f"status changes (last {int(hours)} h)")


def sync_status_history(issue_keys: list = None, project: str = None, engine=None,
                        fetch=fetch_status_changelog) -> dict:
    """Rewrite the status transitions of `issue_keys` (None = every card of `project`, or every card).
    A key jira_knowledge does not hold is skipped (the history row references it); a card Jira will
    not answer for is named in `failed` and the others still land — each card in its own savepoint."""
    engine = engine or create_engine(settings.DATABASE_URI)

    with engine.connect() as conn:
        known = {r[0] for r in conn.execute(text("SELECT issue_key FROM jira_knowledge"))}
    if issue_keys is None:
        # jira_knowledge also holds the KB's own rows (<KEY>-DESIGN, <KEY>-DEPLOY) — no Jira card has
        # those keys; asking Jira for each was 103 404s in ONODE's first backfill
        issue_keys = sorted(k for k in known if CARD_KEY.match(k)
                            and (not project or k.split("-")[0] == project))
    skipped = [k for k in issue_keys if k not in known]
    keys = [k for k in issue_keys if k in known]

    total_rows, failed = 0, []
    with engine.begin() as conn:
        for key in keys:
            try:
                rows = fetch(key)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"⚠️ {key}: changelog fetch failed — {e}")
                failed.append(key)
                continue
            with conn.begin_nested():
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
        if _view_needs_drop(conn):
            conn.execute(text("DROP VIEW IF EXISTS ticket_cycle_times"))
        conn.execute(text(VIEW_DDL))

    logger.info(f"✅ Synced {total_rows} transitions for {len(keys) - len(failed)} issues "
                f"({len(skipped)} not in jira_knowledge, view ticket_cycle_times refreshed)")
    return {"success": not failed, "issues": len(keys) - len(failed), "transitions": total_rows,
            "failed": failed, "skipped": skipped}


def _view_needs_drop(conn) -> bool:
    """An older view whose columns are not a prefix of today's cannot be replaced in place."""
    cols = [r[0] for r in conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'ticket_cycle_times' "
        "ORDER BY ordinal_position"))]
    want = ["issue_key", "summary", "story_point", "started_at", "done_at", "cycle_days", "issue_type", "is_subtask"]
    return bool(cols) and cols != want[:len(cols)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("keys", nargs="*", help="issue keys (default: every card in jira_knowledge)")
    ap.add_argument("--since-hours", type=int, help="only cards whose status changed in the last N hours")
    ap.add_argument("--project", help="every card of this project in jira_knowledge")
    a = ap.parse_args(argv)
    if a.since_hours is not None:
        keys = changed_keys(a.since_hours)
        print(f"status changed in the last {a.since_hours} h: {len(keys)} card(s)")
    else:
        keys = a.keys or None
    result = sync_status_history(keys, project=a.project)
    print(result)
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())
