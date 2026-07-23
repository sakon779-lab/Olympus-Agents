"""Create/update the 'Agent Token Usage' Grafana dashboard (multi-panel).

Reads agent_token_usage (populated by core/token_usage.py on every LLM call) and renders:
total tokens, calls, throughput, per-agent breakdown, and tokens-per-call over time.

    python tools/create_token_dashboard.py
"""
import sys
import os
import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.config import settings

DS = settings.GRAFANA_POSTGRES_UID
UID = "olympus-token-usage"


def _target(sql, fmt="table"):
    return [{"datasource": {"type": "postgres", "uid": DS}, "format": fmt,
             "rawQuery": True, "rawSql": sql, "refId": "A"}]


def _panel(title, ptype, sql, x, y, w, h, fmt="table", unit=None):
    p = {"title": title, "type": ptype,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "datasource": {"type": "postgres", "uid": DS},
         "targets": _target(sql, fmt),
         "fieldConfig": {"defaults": {"color": {"mode": "palette-classic"}}, "overrides": []}}
    if unit:
        p["fieldConfig"]["defaults"]["unit"] = unit
    return p


PANELS = [
    _panel("Total tokens (in+out)", "stat",
           "SELECT COALESCE(SUM(input_tokens+output_tokens),0) AS total FROM agent_token_usage",
           0, 0, 6, 4),
    _panel("LLM calls", "stat",
           "SELECT COUNT(*) AS calls FROM agent_token_usage", 6, 0, 6, 4),
    _panel("Throughput (tokens/sec)", "stat",
           "SELECT ROUND((SUM(output_tokens)/NULLIF(SUM(eval_duration_s),0))::numeric,1) AS tok_per_s "
           "FROM agent_token_usage", 12, 0, 6, 4),
    _panel("Total time in LLM (s)", "stat",
           "SELECT ROUND(COALESCE(SUM(total_duration_s),0)::numeric,1) AS seconds FROM agent_token_usage",
           18, 0, 6, 4, unit="s"),
    _panel("Output tokens per agent", "barchart",
           "SELECT agent, SUM(output_tokens) AS output_tokens, SUM(input_tokens) AS input_tokens "
           "FROM agent_token_usage GROUP BY agent ORDER BY output_tokens DESC",
           0, 4, 12, 9),
    _panel("Per-agent summary", "table",
           "SELECT agent, COUNT(*) AS calls, SUM(input_tokens) AS in_tok, SUM(output_tokens) AS out_tok, "
           "ROUND(AVG(output_tokens)) AS avg_out, ROUND(AVG(total_duration_s)::numeric,1) AS avg_dur_s, "
           "ROUND((SUM(output_tokens)/NULLIF(SUM(eval_duration_s),0))::numeric,1) AS tok_per_s "
           "FROM agent_token_usage GROUP BY agent ORDER BY out_tok DESC",
           12, 4, 12, 9),
    _panel("Tokens per call over time", "timeseries",
           "SELECT ts AS time, (input_tokens+output_tokens) AS tokens_per_call, agent "
           "FROM agent_token_usage ORDER BY ts",
           0, 13, 24, 8, fmt="time_series"),
]

payload = {
    "dashboard": {
        "id": None, "uid": UID, "title": "Agent Token Usage",
        "description": "Per-call LLM token spend by agent (Olympus)",
        "tags": ["olympus", "tokens"], "timezone": "browser",
        "panels": PANELS, "schemaVersion": 38,
        "time": {"from": "now-6h", "to": "now"},
    },
    "overwrite": True, "message": "Olympus token-usage dashboard",
}

if __name__ == "__main__":
    if not settings.GRAFANA_API_KEY or not DS:
        print("❌ Missing GRAFANA_API_KEY or GRAFANA_POSTGRES_UID"); sys.exit(1)
    r = requests.post(f"{settings.GRAFANA_URL.rstrip('/')}/api/dashboards/db",
                      headers={"Authorization": f"Bearer {settings.GRAFANA_API_KEY}",
                               "Content-Type": "application/json"},
                      json=payload)
    if r.status_code == 200:
        print(f"✅ Dashboard: {settings.GRAFANA_URL.rstrip('/')}{r.json().get('url')}")
    else:
        print(f"❌ {r.status_code}: {r.text[:300]}")
