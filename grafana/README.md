# Grafana dashboards (version-controlled backup)

Exported JSON models of the Grafana dashboards so the hand-tuned layouts aren't lost
if Grafana's storage is wiped. `id` is stripped (env-specific); `uid` is the stable key.

| File | Dashboard |
|------|-----------|
| `dashboards/agent-token-usage.json` | Agent Token Usage — token spend per agent + **per project** (Jira key prefix), with a **Project** dropdown and time-range scoping |
| `dashboards/olympus-qa-overview.json` | Olympus QA Overview |

## A dashboard from a request (the code-gen path)
Apollo's MCP tool `create_dashboard(request)` — and `python -m core.tools.grafana_ops "<request>"` —
turns a plain-language request into ONE read-only SQL query (the schema is in `_SCHEMA_DOC`), runs it
against Postgres to prove it works, then builds the dashboard through Grafana's API (tags
`ai-generated`; the request is kept in its description). That dashboard lives only in Grafana's own
storage. To keep it, export it as code: `python -m core.tools.grafana_ops --export <uid>` writes
`dashboards/<slug>.json`, which provisioning loads on every Grafana — edit or move the file, not the UI.
The four early outputs of this path (pass rate per issue key, passed vs failed per run, tickets by
status, `[Test] Story Points per Ticket`) were removed on 1 Jan 2027; their JSON is in git history and
`logs/kb_backups/grafana_20270101/`.

## Re-import
- **UI:** Grafana → Dashboards → Import → upload/paste the JSON.
- **API:** `POST /api/dashboards/db` with `{"dashboard": <json>, "overwrite": true}`.

## Note on the datasource
Panels reference the Postgres datasource by uid `dffvuiku4xk3kc` (see `GRAFANA_POSTGRES_UID`
in `.env`). On a fresh Grafana the datasource uid must match, or remap it after import.

## Re-export after editing in the UI
Re-run the export (Grafana API → `/api/dashboards/uid/<uid>`) and overwrite these files,
then commit — keeps the repo copy in sync with what's live.

## Provisioning (auto-load on startup)
`provisioning/dashboards/olympus.yaml` tells Grafana to load every JSON under
`/var/lib/grafana/dashboards` on startup (matched by `uid`, so no duplicates;
`allowUiUpdates: true` so UI tweaks still work — re-export afterward).
`provisioning/datasources/postgres.yaml` recreates the Postgres datasource
(uid `dffvuiku4xk3kc`) for a fresh Grafana.

**Currently active** by copying these into the running container + a restart:
```bash
docker exec grafana mkdir -p /var/lib/grafana/dashboards
docker cp grafana/provisioning/dashboards/olympus.yaml grafana:/etc/grafana/provisioning/dashboards/
docker cp grafana/dashboards/. grafana:/var/lib/grafana/dashboards/
docker restart grafana
```

⚠️ **The grafana container has NO persistent volume** — `/var/lib/grafana` (dashboards,
datasources, API keys) and the copied provisioning files live only in the container's
writable layer. A `docker restart` keeps them; a `docker rm`/recreate WIPES everything.
For real resilience, run Grafana from a compose file with a named volume for
`/var/lib/grafana` and bind-mount `grafana/provisioning` + `grafana/dashboards` — then
these files are the source of truth and survive recreation. (Datasource provisioning
above is what makes that recreation safe.)
