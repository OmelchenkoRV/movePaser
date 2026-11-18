# Grafana Cloud + Loki Logging Guide

Structured log aggregation for the Rightmove Property Scraper running on IONOS VPS.

---

## Table of Contents

1. [Why Grafana Cloud + Loki](#why-grafana-cloud--loki)
2. [Architecture Overview](#architecture-overview)
3. [Prerequisites Checklist](#prerequisites-checklist)
4. [Step 1 — Create Grafana Cloud Account](#step-1--create-grafana-cloud-account)
5. [Step 2 — Switch to JSON Logging](#step-2--switch-to-json-logging)
6. [Step 3 — Add Promtail to Docker Compose](#step-3--add-promtail-to-docker-compose)
7. [Step 4 — Configure Promtail](#step-4--configure-promtail)
8. [Step 5 — Add Environment Variables](#step-5--add-environment-variables)
9. [Step 6 — Deploy and Verify](#step-6--deploy-and-verify)
10. [Step 7 — Create Grafana Dashboards](#step-7--create-grafana-dashboards)
11. [Step 8 — Set Up Alerts](#step-8--set-up-alerts)
12. [Settings Reference](#settings-reference)
13. [Useful LogQL Queries](#useful-logql-queries)
14. [Troubleshooting](#troubleshooting)

---

## Why Grafana Cloud + Loki

### Reasons to choose this option

| Factor | Detail |
|---|---|
| **Cost** | Free tier: 50GB ingestion/month, 14-day retention — sufficient for this scraper |
| **VPS resource usage** | Promtail agent uses ~50MB RAM, negligible CPU |
| **Zero code changes to workers** | Promtail reads Docker container stdout automatically |
| **No self-hosted storage** | Logs stored in Grafana Cloud, survive container/VPS restarts |
| **SQL + logs in one UI** | Grafana can query both Loki (logs) and PostgreSQL (business data) |
| **Structured search** | JSON log lines are parsed automatically — filter by `level`, `task_id`, `worker_id` |
| **Alerting included** | Email/Slack/webhook alerts on error spikes without extra tooling |
| **Scales up easily** | If volume grows, upgrade Grafana plan — no architecture change |

### What you get

- Live log tail in Grafana Explore
- Search across all containers by level, logger name, task type
- Error rate dashboards
- Alerts when errors spike or workers go silent
- 14-day log history searchable by any JSON field

---

## Architecture Overview

```
IONOS VPS
├── Docker: rightmove_worker  →  stdout (JSON)  ─┐
├── Docker: rightmove_minio   →  stdout          ─┼──► Promtail container
└── Docker: promtail          reads all above ────┘
                                      │
                                      │ HTTPS (push)
                                      ▼
                            Grafana Cloud (Loki)
                                      │
                                      ▼
                            Grafana UI — search, dashboards, alerts
```

- Workers write JSON logs to **stdout** (Docker captures this)
- **Promtail** runs as a sidecar container, reads all Docker container logs via the Docker socket
- Promtail ships logs to **Grafana Cloud Loki** over HTTPS
- **Grafana** provides the query/dashboard/alert UI

Local files (`logs/app.log`, `logs/errors.log`) are kept as a fallback — they still work if Grafana Cloud is unreachable.

---

## Prerequisites Checklist

- [ ] IONOS VPS running with Docker and Docker Compose installed
- [ ] Application deployed via `docker-compose.prod.yml`
- [ ] SSH access to VPS
- [ ] Email address to create Grafana Cloud account
- [ ] `.env` file on VPS accessible for adding new variables

---

## Step 1 — Create Grafana Cloud Account

- [ ] Go to [grafana.com](https://grafana.com) → **Start for free**
- [ ] Sign up with email (no credit card required for free tier)
- [ ] Choose a stack name (e.g. `movepaser`) and region closest to your VPS (EU West recommended for IONOS)
- [ ] After setup, note your **stack slug** — visible in the URL: `https://movepaser.grafana.net`

### Get Loki credentials

- [ ] In Grafana Cloud portal → **My Account** → **Stack** → **Loki** → **Details**
- [ ] Note the following — you will need them in Step 5:
  - **Loki URL**: `https://logs-prod-XXX.grafana.net` (the exact URL shown)
  - **User ID**: numeric, shown as "User"
  - **API Key**: click **Generate now** → name it `promtail-vps` → copy the key immediately (shown only once)

---

## Step 2 — Switch to JSON Logging

The only code change required. Promtail can parse plain-text logs but JSON enables field-level filtering in Grafana.

### Install dependency

```bash
pip install python-json-logger
```

Add to `requirements.txt`:
```
python-json-logger==2.0.7
```

### Update `utils/logging_config.py`

Replace the `detailed_formatter` and `simple_formatter` definitions with a JSON formatter, and add a `LOG_FORMAT` environment variable switch so plain text still works locally.

```python
"""
Logging configuration for the Rightmove Property Scraper
"""
import logging
import logging.handlers
import os
from pathlib import Path


def setup_logging():
    """Configure application-wide logging"""
    log_dir = Path('logs')
    log_dir.mkdir(exist_ok=True)

    log_level_name = os.getenv('LOG_LEVEL', 'INFO').upper()
    log_level = getattr(logging, log_level_name, logging.INFO)
    log_format = os.getenv('LOG_FORMAT', 'text').lower()  # 'json' or 'text'

    if log_format == 'json':
        from pythonjsonlogger import jsonlogger
        formatter = jsonlogger.JsonFormatter(
            fmt='%(asctime)s %(name)s %(levelname)s %(message)s',
            datefmt='%Y-%m-%dT%H:%M:%SZ',
            rename_fields={
                'asctime': 'timestamp',
                'name': 'logger',
                'levelname': 'level',
            }
        )
    else:
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.handlers.clear()

    # Console handler — always present (Docker captures stdout)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    # File handler — kept as local fallback
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / 'app.log',
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding='utf-8'
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    # Error-only file — kept as local fallback
    error_handler = logging.handlers.RotatingFileHandler(
        log_dir / 'errors.log',
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding='utf-8'
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    root_logger.addHandler(error_handler)

    # Suppress noisy third-party loggers
    logging.getLogger('asyncpg').setLevel(logging.WARNING)
    logging.getLogger('urllib3').setLevel(logging.WARNING)
    logging.getLogger('playwright').setLevel(logging.WARNING)

    logging.info("Logging configured", extra={"log_level": log_level_name, "log_format": log_format})


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
```

- [ ] Update `utils/logging_config.py` as above
- [ ] Add `python-json-logger==2.0.7` to `requirements.txt`
- [ ] Rebuild Docker image after this change: `docker compose -f docker-compose.yml -f docker-compose.prod.yml build`

---

## Step 3 — Add Promtail to Docker Compose

Add the Promtail service to `docker-compose.prod.yml`.

```yaml
# docker-compose.prod.yml — add this service alongside existing ones

services:
  postgres_worker:
    # ... existing config unchanged ...
    environment:
      LOG_FORMAT: json       # Enable JSON logging in production
      LOG_LEVEL: ${LOG_LEVEL:-INFO}
      # ... rest of existing env vars ...

  promtail:
    image: grafana/promtail:2.9.0
    container_name: rightmove_promtail
    restart: always
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock   # Read Docker container logs
      - ./promtail-config.yml:/etc/promtail/config.yml:ro
    networks:
      - rightmove_network
    command: -config.file=/etc/promtail/config.yml
    depends_on:
      - postgres_worker
```

- [ ] Add `promtail` service to `docker-compose.prod.yml`
- [ ] Add `LOG_FORMAT: json` to `postgres_worker` environment in `docker-compose.prod.yml`

---

## Step 4 — Configure Promtail

Create `promtail-config.yml` in the project root (same directory as `docker-compose.yml`).

```yaml
# promtail-config.yml

server:
  http_listen_port: 9080
  grpc_listen_port: 0
  log_level: warn   # Promtail's own logs — warn to reduce noise

positions:
  filename: /tmp/positions.yaml   # Tracks which log lines have been sent

clients:
  - url: ${LOKI_URL}/loki/api/v1/push
    basic_auth:
      username: ${LOKI_USER_ID}
      password: ${LOKI_API_KEY}
    tenant_id: ${LOKI_USER_ID}

scrape_configs:
  - job_name: docker
    docker_sd_configs:
      - host: unix:///var/run/docker.sock
        refresh_interval: 10s
        filters:
          # Only collect logs from containers in our network
          - name: network
            values: ["rightmove_network"]

    relabel_configs:
      # Use container name as the "container" label
      - source_labels: [__meta_docker_container_name]
        regex: "/(.*)"
        target_label: container

      # Add compose project label
      - source_labels: [__meta_docker_compose_project]
        target_label: compose_project

      # Add compose service label
      - source_labels: [__meta_docker_compose_service]
        target_label: service

    pipeline_stages:
      # Parse JSON log lines — extracts level, logger, message as Loki labels/fields
      - json:
          expressions:
            level:     level
            logger:    logger
            task_type: task_type
            worker_id: worker_id

      # Promote log level to a Loki label for fast filtering
      - labels:
          level:
          task_type:

      # Set timestamp from the log record (not ingestion time)
      - timestamp:
          source: timestamp
          format: "2006-01-02T15:04:05Z"
          fallback_formats:
            - "2006-01-02 15:04:05"
```

- [ ] Create `promtail-config.yml` in project root on VPS
- [ ] Add the file to `.gitignore` if it will contain secrets (use env var substitution as above — no secrets in the file itself)

> **Note:** Promtail supports environment variable substitution in its config file natively. The `${LOKI_URL}` etc. are resolved from the container's environment at startup.

---

## Step 5 — Add Environment Variables

### On the VPS — add to `.env`

```bash
# Grafana Cloud Loki
LOKI_URL=https://logs-prod-XXX.grafana.net     # From Step 1 — your exact Loki URL
LOKI_USER_ID=123456                             # Numeric User ID from Step 1
LOKI_API_KEY=glc_eyJ...                         # API key generated in Step 1

# Logging format
LOG_FORMAT=json
LOG_LEVEL=INFO
```

- [ ] Get values from Grafana Cloud portal (Step 1)
- [ ] Add all four variables to `.env` on VPS
- [ ] Verify no trailing spaces or newlines around the API key

### Pass variables to Promtail container

Promtail reads environment variables automatically when they are passed via Docker Compose. Add to `docker-compose.prod.yml` under the `promtail` service:

```yaml
  promtail:
    # ... image, volumes etc ...
    environment:
      - LOKI_URL=${LOKI_URL}
      - LOKI_USER_ID=${LOKI_USER_ID}
      - LOKI_API_KEY=${LOKI_API_KEY}
```

- [ ] Add environment block to `promtail` service in `docker-compose.prod.yml`

---

## Step 6 — Deploy and Verify

### On VPS

```bash
# Pull latest code (includes logging_config.py change and promtail-config.yml)
git pull

# Rebuild worker image (picks up python-json-logger)
docker compose -f docker-compose.yml -f docker-compose.prod.yml build postgres_worker

# Start all services including Promtail
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d

# Check Promtail is running
docker ps | grep promtail

# Check Promtail logs for connection errors
docker logs rightmove_promtail --tail 50
```

Expected healthy Promtail output:
```
level=info msg="Promtail started"
level=info msg="prometheus remote write" url=https://logs-prod-XXX.grafana.net/...
```

### Verify JSON logs from worker

```bash
docker logs rightmove_worker --tail 20
```

Expected JSON output:
```json
{"timestamp": "2024-01-15T10:23:11Z", "logger": "workers.geocoding", "level": "INFO", "message": "Starting reverse geocoding worker"}
```

### Verify logs appear in Grafana

- [ ] Log in to Grafana Cloud → **Explore** (compass icon)
- [ ] Select **Loki** datasource
- [ ] Run query: `{container="rightmove_worker"}`
- [ ] You should see log lines within 30–60 seconds of the container producing them

- [ ] Worker produces JSON logs on stdout
- [ ] `docker logs rightmove_promtail` shows no `level=error` lines
- [ ] Logs visible in Grafana Explore within 60 seconds

---

## Step 7 — Create Grafana Dashboards

**Done (2026-11-18):** dashboard **movePaser worker** (uid `movepaser-worker`) in the
folder **movePaser**, on the `grafanacloud-omelchenkorv-logs` data source. Pick that
data source, not `…-alert-state-history`, which only holds Grafana's own alert history.

Two things shape every query below:

- `level` is already a stream label (Promtail promotes it), so filter on it in the
  selector: `{container="rightmove_worker", level="ERROR"}`. No `| json` needed.
- Some worker lines are not JSON (prints, tracebacks). A metric query that runs
  `| json` over them fails with `JSONParserErr`, so add `| __error__=""` after it.
  `task_type` is not a label in practice (no log line carries it), so filter task
  logs by logger instead.

### Row "Worker health"

| Panel | Type | Query |
|---|---|---|
| Errors (24h) | Stat, red from 1 | `sum(count_over_time({container="rightmove_worker", level=~"ERROR\|CRITICAL"} [24h]))` |
| Warnings (24h) | Stat | `sum(count_over_time({container="rightmove_worker", level="WARNING"} [24h]))` |
| Watchlist runs (24h) | Stat | `sum(count_over_time({container="rightmove_worker"} \|= "Watchlist check complete" [24h]))` |
| Pushes sent (24h) | Stat | `sum(count_over_time({container="rightmove_worker"} \|= "Push sent" [24h]))` |
| Log volume by level | Time series, bars | `sum by (level) (count_over_time({container="rightmove_worker", level=~".+"} [$__auto]))`, plus `level=""` as "no level (not JSON)" |
| Recent errors | Logs | `{container="rightmove_worker", level=~"ERROR\|CRITICAL"}` |
| Warnings | Logs | `{container="rightmove_worker", level="WARNING"}` |
| Geocoding task logs | Logs | `{container="rightmove_worker"} \| json \| __error__="" \| logger=~"workers\\.geocoding.*"` |
| Warnings and errors by logger | Time series, bars | `sum by (logger, level) (count_over_time({container="rightmove_worker", level=~"WARNING\|ERROR\|CRITICAL"} \| json \| __error__="" [$__auto]))` |

### Row "Watchlist"

| Panel | Type | Query |
|---|---|---|
| Watchlist requests and outcomes | Time series, bars | `sum(sum_over_time({container="rightmove_worker"} \|= "Watchlist check complete" \| json \| __error__="" \| unwrap checked [$__auto]))`, the same with `unwrap errors` and `unwrap targeted` |
| Skipped runs by reason | Time series, bars | `sum by (reason) (count_over_time({container="rightmove_worker"} \|= "Watchlist check skipped" \| json \| __error__="" [$__auto]))` |
| Watchlist and push logs | Logs | `{container="rightmove_worker"} \| json \| __error__="" \| logger=~"workers\\.(watchlist\|push).*"` |

- [x] Create Worker Health dashboard with at least the error count and recent errors panels
- [x] Save dashboard

---

## Step 8 — Set Up Alerts

**Done (2026-11-18):** three Grafana-managed rules in the folder **movePaser**, all
routed by the default notification policy to the contact point **movePaser email**.
Each one ends in a Reduce (Last) and a Threshold expression; the query type is Instant.

### Alert: errors in last 15 minutes

```
Name: Worker errors spike           (group "worker", evaluated every 1m)
Query (Loki, Instant):
  sum(count_over_time({container="rightmove_worker", level=~"ERROR|CRITICAL"} [15m]))

Condition: IS ABOVE 5
Pending period: 5m
No data: OK          # no errors means no series, which is normal
Error: Error
```

### Alert: worker has gone silent

```
Name: Worker producing no logs      (group "worker", evaluated every 1m)
Query (Loki, Instant):
  sum(count_over_time({container="rightmove_worker"} [30m]))

Condition: IS BELOW 1
Pending period: 5m
No data: Alerting    # silence means no series
Error: Error
```

The window is 30 minutes, not 10: the worker can be quiet for 10 minutes on a normal
night, but the watchlist check logs at least one line every 15 minutes, day and night.

### Alert: watchlist check has stopped (NFR-10)

The watchlist check logs one `Watchlist check complete` line for every run
that was not skipped. It runs only from 07:00 to 21:00 London time, so the
rule looks back 22 hours: any 22-hour window holds at least 12 active
hours, and nights alone never fire it. No application code is involved.

```
Name: Watchlist check silent        (group "watchlist", evaluated every 15m)
Query (Loki, Instant):
  sum(count_over_time({container="rightmove_worker"} |= "Watchlist check complete" [22h]))

Condition: IS BELOW 1
Pending period: 0s
No data: Alerting
Error: Error
```

A count over no matching lines returns no series rather than 0, so **No
data** must be set to **Alerting**, or the rule never fires. The query has
no `| json` stage, so a line that is not JSON can never make it fail. Expect
it after a long back-off (Rightmove refusing requests), with the worker
down, or with the `watchlist_check_15m` schedule disabled. Days with no
watched houses still log a summary per run, with `due` 0.

### Notification channel

Grafana → **Alerting** → **Contact points**: **movePaser email** (type Email). The
default policy under **Alerting** → **Notification policies** sends every alert to
it, grouped by folder and alert name. Press **Test** on the contact point to check
delivery.

- [x] Create error spike alert
- [x] Create worker silence alert
- [x] Create watchlist check silent alert
- [x] Create contact point and link it to the alerts (default policy)
- [ ] Trigger a test alert to confirm delivery (the contact point's **Test** button)

---

## Settings Reference

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `LOG_LEVEL` | `INFO` | Python log level: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `LOG_FORMAT` | `text` | Set to `json` in production for structured logs |
| `LOKI_URL` | — | Grafana Cloud Loki push URL |
| `LOKI_USER_ID` | — | Numeric Loki user ID |
| `LOKI_API_KEY` | — | Grafana Cloud API key |

### Promtail version

This guide uses `grafana/promtail:2.9.0`. Check [Promtail releases](https://github.com/grafana/loki/releases) for the latest stable version. Pin the version in `docker-compose.prod.yml` — do not use `latest` tag in production.

### Log retention

Grafana Cloud free tier retains logs for **14 days**. Paid plans extend this. Local `logs/app.log` and `logs/errors.log` on the VPS remain as additional fallback with their own rotation (10MB × 5 = 50MB max).

### Loki label cardinality

Loki is optimised for **low-cardinality labels**. The config above uses `level` and `task_type` as labels (5–10 distinct values each). Do **not** make `task_id`, `address_id`, or any high-cardinality field a label — keep them as log line fields accessed via `| json`.

---

## Useful LogQL Queries

Save these in Grafana Explore for quick access. `level` is a stream label; after
`| json`, add `| __error__=""` to skip the lines that are not JSON.

```logql
# All worker logs
{container="rightmove_worker"}

# Errors only
{container="rightmove_worker", level="ERROR"}

# Errors with traceback
{container="rightmove_worker", level="ERROR"} | json | __error__="" | line_format "{{.message}} {{.exc_info}}"

# Geocoding (task_type is not a label; use the logger)
{container="rightmove_worker"} | json | __error__="" | logger=~"workers\\.geocoding.*"

# Logs for a specific task ID
{container="rightmove_worker"} | json | __error__="" | task_id="42"

# Warning and above
{container="rightmove_worker", level=~"WARNING|ERROR|CRITICAL"}

# Count warnings and errors per logger in the last hour
sum by (logger) (
  count_over_time(
    {container="rightmove_worker", level=~"WARNING|ERROR|CRITICAL"} | json | __error__="" [1h]
  )
)

# All containers — useful during debugging
{container=~"rightmove_.+"}

# Scraper logs only (by logger name)
{container="rightmove_worker"} | json | __error__="" | logger=~"scraper.*"

# One watchlist run summary per line: checked, errors, targeted, skipped reason
{container="rightmove_worker"} |~ "Watchlist check (complete|skipped)"
```

---

## Troubleshooting

### Promtail container exits immediately

```bash
docker logs rightmove_promtail
```

Common causes:
- **Config file not found**: Check `promtail-config.yml` exists at project root and the volume mount path is correct
- **Invalid YAML**: Validate with `docker run --rm -v $(pwd)/promtail-config.yml:/etc/promtail/config.yml grafana/promtail:2.9.0 -config.file=/etc/promtail/config.yml -check-syntax`
- **Env vars not set**: Run `docker exec rightmove_promtail env | grep LOKI` to verify variables are passed

### Logs not appearing in Grafana

1. Check Promtail is actually running: `docker ps | grep promtail`
2. Check Promtail has no errors: `docker logs rightmove_promtail --tail 100`
3. Verify credentials — wrong `LOKI_USER_ID` gives a `401 Unauthorized` in Promtail logs
4. Check the Loki URL matches exactly what Grafana Cloud shows — the region suffix (`prod-eu-west-0` etc.) varies
5. In Grafana Explore, try a wider time range — default view may be "Last 1 hour" but logs may be older

### Logs appear in Grafana but JSON fields not parsed

- Verify the worker is actually producing JSON: `docker logs rightmove_worker --tail 5`
- If output is plain text, `LOG_FORMAT=json` env var is not reaching the container — check `docker-compose.prod.yml`
- If output is JSON but fields missing in Grafana, check the `pipeline_stages.json.expressions` in `promtail-config.yml` match your actual JSON field names

### Worker logs appear but level filter returns no results

The `level` field must exist in the JSON. Check your actual log output:
```bash
docker logs rightmove_worker --tail 5 | python3 -m json.tool
```
If the field is named differently (e.g. `levelname` instead of `level`), update either the `rename_fields` in `logging_config.py` or the `expressions` in `promtail-config.yml` to match.

### Authentication error (401) from Grafana Cloud

- API key may have expired or been deleted — regenerate in Grafana Cloud portal
- Ensure `LOKI_USER_ID` is the numeric ID, not the username string
- The `tenant_id` in `promtail-config.yml` must match `LOKI_USER_ID`

### High memory usage from Promtail

Default Promtail memory usage is ~50–100MB. If it grows:
- Check the `positions.yaml` file is persisting between restarts (add a named volume for `/tmp` if needed)
- Reduce `refresh_interval` in `docker_sd_configs` if you have many containers

### Grafana free tier limit reached

The free tier allows 50GB/month ingestion. To stay within limits:
- Keep `LOG_LEVEL=INFO` in production (not DEBUG)
- Ensure `[DEBUG]` print statements are converted to `logger.debug()` (not shipped to Loki)
- Check ingestion usage in Grafana Cloud portal → **My Account** → **Usage**

---

## Related Documents

- `docs/IONOS_DEPLOYMENT.md` — VPS deployment and Docker Compose setup
- `docs/SECRETS_MANAGEMENT_GUIDE.md` — Managing `.env` and secrets on VPS
- `utils/logging_config.py` — Python logging configuration
- `run_postgres_worker.py` — Worker entry point that calls `setup_logging()`
