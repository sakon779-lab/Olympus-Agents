# Grafana dashboards (version-controlled backup)

Exported JSON models of the Grafana dashboards so the hand-tuned layouts aren't lost
if Grafana's storage is wiped. `id` is stripped (env-specific); `uid` is the stable key.

| File | Dashboard |
|------|-----------|
| `dashboards/agent-token-usage.json` | Agent Token Usage — token spend per agent + **per project** (Jira key prefix), with a **Project** dropdown and time-range scoping |
| `dashboards/olympus-qa-overview.json` | Olympus QA Overview |
| `dashboards/pass-rate-percentage-per-issue-key.json` | Pass Rate % per Issue Key |
| `dashboards/passed-vs-failed-tests-per-run.json` | Passed vs Failed Tests Per Run |
| `dashboards/ticket-status.json` | Ticket Status |
| `dashboards/test-story-points-per-ticket.json` | [Test] Story Points per Ticket |

## Re-import
- **UI:** Grafana → Dashboards → Import → upload/paste the JSON.
- **API:** `POST /api/dashboards/db` with `{"dashboard": <json>, "overwrite": true}`.

## Note on the datasource
Panels reference the Postgres datasource by uid `dffvuiku4xk3kc` (see `GRAFANA_POSTGRES_UID`
in `.env`). On a fresh Grafana the datasource uid must match, or remap it after import.

## Re-export after editing in the UI
Re-run the export (Grafana API → `/api/dashboards/uid/<uid>`) and overwrite these files,
then commit — keeps the repo copy in sync with what's live.
