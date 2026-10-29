import re
import requests
import logging
import json
from core.config import settings

logger = logging.getLogger("GrafanaOps")

def create_dashboard_from_sql(title: str, sql_query: str, panel_type: str = "timeseries",
                              description: str = "", dashboard_uid=None) -> dict:
    """
    สร้าง Grafana Dashboard ใหม่ผ่าน API โดยอิงจาก SQL Query ที่ AI คิดมาให้
    panel_type ที่รองรับ: 'timeseries', 'barchart', 'stat', 'table'
    """

    grafana_url = getattr(settings, "GRAFANA_URL", "http://localhost:3000")
    api_key = getattr(settings, "GRAFANA_API_KEY", "")
    datasource_uid = getattr(settings, "GRAFANA_POSTGRES_UID", "")

    if not api_key or not datasource_uid:
        return {"success": False, "error": "Missing GRAFANA_API_KEY or GRAFANA_POSTGRES_UID in config"}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    dashboard_payload = {
        "dashboard": {
            "id": None,           # <--- [จุดที่ 1] บังคับให้ Grafana อัปเดตผ่าน UID โดยไม่สน ID ใน DB
            "uid": dashboard_uid,
            "title": title,
            "description": description,
            "tags": ["ai-generated", "hermes"],
            "timezone": "browser",
            "panels": [
                {
                    "title": title,
                    "type": panel_type,
                    "gridPos": {"h": 9, "w": 12, "x": 0, "y": 0},
                    "datasource": {
                        "type": "postgres",
                        "uid": datasource_uid
                    },
                    "targets": [
                        {
                            "datasource": {
                                "type": "postgres",
                                "uid": datasource_uid
                            },
                            "format": "time_series" if panel_type == "timeseries" else "table",
                            "rawQuery": True,
                            "rawSql": sql_query,
                            "refId": "A"
                        }
                    ],
                    "fieldConfig": {
                        "defaults": {
                            "color": {"mode": "palette-classic"},
                            "custom": {
                                "lineWidth": 2,
                                "fillOpacity": 20
                            }
                        }
                    }
                }
            ],
            "schemaVersion": 38
        },
        "overwrite": True,
        "message": "Auto-updated by Olympus-Agents" # (Option) ใส่ note ไว้ใน history ของบอร์ด
    }

    api_endpoint = f"{grafana_url.rstrip('/')}/api/dashboards/db"

    try:
        logger.info(f"📊 Sending request to Grafana to create dashboard: '{title}'")
        response = requests.post(api_endpoint, headers=headers, json=dashboard_payload)

        if response.status_code == 200:
            result = response.json()
            dashboard_url = f"{grafana_url.rstrip('/')}{result.get('url')}"
            returned_uid = result.get('uid') # <--- [จุดที่ 2] ดึง uid ที่ Grafana สร้าง/อัปเดต ให้

            logger.info(f"✅ Dashboard created successfully! URL: {dashboard_url} | UID: {returned_uid}")
            return {
                "success": True,
                "message": f"Dashboard '{title}' saved successfully.",
                "url": dashboard_url,
                "dashboard_uid": returned_uid # <--- ส่งกลับให้ Agent เอาไปจำไว้ใน Context
            }
        else:
            logger.error(f"❌ Grafana API Error: {response.status_code} - {response.text}")
            return {"success": False, "error": response.text}

    except Exception as e:
        logger.error(f"❌ Exception in create_dashboard: {e}")
        return {"success": False, "error": str(e)}


_SCHEMA_DOC = """Analytics tables (PostgreSQL, read-only):
- test_runs(run_id, source, build_number, started_at timestamptz, duration_s, total, passed, failed, skipped, infra_failure boolean)
    one row per test execution (e.g. a Jenkins build). run_id like 'jenkins-6'.
    infra_failure=true means the ENVIRONMENT died before the tests ran (e.g. DB down, 0 passed in
    milliseconds) — such a run is history, NOT a verdict. Any "latest result"/pass-rate query must
    filter WHERE NOT infra_failure, and a dashboard should show flagged runs separately.
- test_case_results(run_id, tc_id, issue_key, test_name, status, duration_s, error_message)
    one row per test case per run. status is 'PASS' or 'FAIL'. issue_key like 'SCRUM-29'.
- jira_knowledge(issue_key, issue_type, parent_key, summary, status, story_point, assignee)
    tickets and design/deploy records. Design rows end in '-DESIGN', deploy rows in '-DEPLOY'.
- project_daily_metrics(snapshot_date date, project_key, category, metric_name, metric_value)
    time-series metrics snapshots.
- agent_token_usage(ts timestamptz, agent, model, input_tokens, output_tokens, total_duration_s, eval_duration_s)
    one row per LLM call. agent like 'Prometheus'/'Athena'/'Themis'. Use for token-spend dashboards
    (SUM(output_tokens) per agent, tokens/sec = output_tokens/eval_duration_s, cost estimates)."""

# ด่าน "อ่านได้เท่านั้น" ย้ายไป core/tools/sql_guard.py แล้ว เพราะมีเส้นที่รัน SQL สองเส้น
# (เส้นนี้ + ask_database_analyst ของ Apollo) และเส้นที่สองไม่มีด่านเลย · ของเดิมที่อยู่ตรงนี้
# เทียบแบบ substring จึงปฏิเสธ created_at/updated_at/deleted_at ทิ้งทั้งที่เป็น SELECT ปกติ
from core.tools.sql_guard import is_readonly_sql as _is_readonly_sql  # noqa: E402


def _validate_sql(sql: str) -> tuple:
    """Run the query (wrapped + LIMIT) to prove it executes. Returns (ok, error)."""
    import psycopg2
    try:
        conn = psycopg2.connect(host=settings.DB_HOST, port=settings.DB_PORT,
                                dbname=settings.DB_NAME, user=settings.DB_USER,
                                password=settings.DB_PASSWORD, connect_timeout=8)
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM ({sql.rstrip(';')}) AS _probe LIMIT 1")
        cur.fetchall()
        cur.close()
        conn.close()
        return True, ""
    except Exception as e:
        return False, str(e).strip()


def create_dashboard_from_request(request: str, dashboard_uid=None) -> dict:
    """NL → dashboard. The LLM writes a read-only SQL + picks a panel type from the
    request and the schema; the SQL is guarded (read-only) and EXECUTED to prove it
    works before the dashboard is created. Retries with the DB error on failure."""
    from core.llm_client import query_qwen

    history = [
        {"role": "system", "content":
            "You turn a dashboard request into ONE JSON object: "
            "{\"title\": str, \"panel_type\": one of [timeseries, barchart, stat, table], "
            "\"sql\": a single read-only PostgreSQL SELECT}. "
            "Use ONLY these tables/columns. For timeseries, the first column must be a time "
            "column aliased as \"time\". No prose outside the JSON.\n\n" + _SCHEMA_DOC},
        {"role": "user", "content": f"Dashboard request: {request}"},
    ]
    last_err = "no attempts"
    for attempt in range(3):
        resp = query_qwen(history, agent="Apollo", temperature=0.0, think=False, timeout=90)
        if resp.startswith("Error:"):
            return {"success": False, "error": f"LLM unavailable: {resp}"}
        m = re.search(r"\{.*\}", resp, re.DOTALL)
        if not m:
            last_err = "model did not return JSON"
            history += [{"role": "assistant", "content": resp},
                        {"role": "user", "content": "Return ONLY the JSON object."}]
            continue
        try:
            spec = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            last_err = f"bad JSON: {e}"
            history += [{"role": "assistant", "content": resp},
                        {"role": "user", "content": f"JSON parse error: {e}. Resend valid JSON."}]
            continue

        sql = str(spec.get("sql", "")).strip()
        if not _is_readonly_sql(sql):
            last_err = "SQL is not a plain read-only SELECT"
            history += [{"role": "assistant", "content": resp},
                        {"role": "user", "content": "SQL must be a single read-only SELECT. Rewrite it."}]
            continue
        ok, err = _validate_sql(sql)
        if not ok:
            last_err = err
            history += [{"role": "assistant", "content": resp},
                        {"role": "user", "content": f"That SQL failed to run: {err}\nFix it (check "
                                                    f"table/column names against the schema) and resend the JSON."}]
            continue

        # validated → create the dashboard
        return create_dashboard_from_sql(
            title=spec.get("title", request)[:120],
            sql_query=sql,
            panel_type=spec.get("panel_type", "table"),
            description=f"Auto-generated from request: {request}",
            dashboard_uid=dashboard_uid,
        )
    return {"success": False, "error": f"could not produce a valid dashboard query after retries: {last_err}"}


# --- สำหรับเทสระบบ ---
if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()

    # 1. จำลองการทำงานครั้งแรก (สร้าง Dashboard ใหม่)
    print("--- 🚀 First Run (Create) ---")
    test_sql_1 = "SELECT issue_key, story_point FROM jira_knowledge WHERE story_point IS NOT NULL;"
    res_create = create_dashboard_from_sql(
        title="[Test] Story Points per Ticket",
        sql_query=test_sql_1,
        panel_type="barchart",
        description="Generated by Olympus Testing (Run 1)"
    )
    print(res_create)

    # 2. จำลองการทำงานครั้งที่สอง (AI ขออัปเดตกราฟเดิม)
    if res_create.get("success"):
        # ดึง UID ที่เพิ่งสร้างสำเร็จออกมา
        saved_uid = res_create.get("dashboard_uid")
        print(f"\n--- 🔄 Second Run (Update Dashboard UID: {saved_uid}) ---")

        # สมมติว่า AI เปลี่ยน Query และเปลี่ยนชื่อกราฟนิดหน่อย
        test_sql_2 = "SELECT issue_key, story_point FROM jira_knowledge WHERE story_point > 3;"
        res_update = create_dashboard_from_sql(
            title="[Test] Story Points per Ticket (Updated)",
            sql_query=test_sql_2,
            panel_type="timeseries",
            description="Updated by Olympus Testing (Run 2)",
            dashboard_uid=saved_uid  # <--- โยน UID กลับเข้าไปเพื่อให้ Grafana รู้ว่าต้องทับบอร์ดไหน
        )
        print(res_update)