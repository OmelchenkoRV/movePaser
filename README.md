# Rightmove Property Monitor

> A production property scraper and change-tracking system for Rightmove.co.uk — built around a custom PostgreSQL task queue, two-phase hash-comparison scraping, immutable snapshot history, and a self-gated CI/CD pipeline.

![python](https://img.shields.io/badge/python-3.12-blue)
![postgres](https://img.shields.io/badge/postgres-15-336791)
![playwright](https://img.shields.io/badge/playwright-chromium-2eaa4a)
![tests](https://img.shields.io/badge/tests-445%2B%20unit-success)
![ci](https://img.shields.io/badge/ci-github%20actions-2088ff)

The system scrapes configurable Rightmove search URLs, normalises property data into a hierarchical geographic schema, only writes a snapshot when something actually changed, geocodes addresses to enrich partial postcodes, and emails interested users when a property they're watching changes. It runs unattended via a built-in PostgreSQL cron-style scheduler, ships to an IONOS VPS over GitHub Actions, and survives Playwright/browser crashes mid-batch.

---

## Highlights

- **Custom task queue on PostgreSQL `LISTEN/NOTIFY`** — no Celery, no Redis. Atomic claim semantics with `FOR UPDATE SKIP LOCKED`, exponential backoff, crash recovery, and a built-in cron-style scheduler. One fewer dependency to operate.
- **Two-phase hash-based scraping** — Phase 1 discovers URLs and hashes each search-result card; Phase 2 only fetches detail pages whose card hash changed. Cuts detail-page traffic by ~10× and keeps the scraper polite.
- **Immutable snapshot history** — the `properties` table is append-only. A new row is written only when meaningful fields differ from the latest snapshot, giving a full audit trail of price drops, status changes, and re-listings.
- **Hierarchical places, recursive-CTE friendly** — county → town → locality → postcode in one self-referential table, backfilled from coordinates via Postcodes.io. Geographic queries are clean.
- **445+ unit tests, PR-gated CI, self-gated deploy** — GitHub Actions runs lint + unit + integration on every PR; the production deploy workflow has its own unit-test gate before SSH-deploying via Docker Compose. E2E runs nightly on schedule, not on every PR, to keep Actions minutes under control on the free plan.

---

## Architecture

```
                        ┌────────────────────────────────┐
                        │           PostgreSQL            │
                        │  ┌──────────────────────────┐  │
                        │  │  Snapshots: properties   │  │
                        │  │  Places: hierarchical    │  │
                        │  │  Tasks: task queue       │  │
   ┌────────────────┐   │  │  Schedules: cron table   │  │   ┌─────────────────┐
   │  scheduler     │──▶│  └──────────────────────────┘  │◀──│  postgres_worker│
   │  (in-DB cron)  │   │      LISTEN / NOTIFY           │   │  (long-running) │
   └────────────────┘   └────────────────────────────────┘   └──────┬──────────┘
                                                                     │
                       ┌──────────────────┬──────────────────────────┤
                       ▼                  ▼                          ▼
                ┌────────────┐    ┌──────────────┐           ┌──────────────┐
                │  scraper   │    │  geocoding   │           │   email      │
                │ (Playwright│    │ (Postcodes.io│           │  (SMTP +     │
                │  + POM)    │    │  + hierarchy)│           │   Jinja2)    │
                └─────┬──────┘    └──────────────┘           └──────────────┘
                      │
                      ▼
                ┌────────────┐
                │   MinIO    │  (S3-compatible image store)
                └────────────┘
```

Workers subscribe via `LISTEN <channel>`; producers enqueue tasks and `NOTIFY` the channel. Claim is atomic (`UPDATE ... WHERE status = 'idle' RETURNING ...`), so the same task never runs twice. The scheduler itself is a row in `scheduled_tasks` with a `next_run_at` column, polled by the worker — cron without cron.

---

## Tech Stack

| Layer | Tool | Why |
|---|---|---|
| Language | Python 3.12, `asyncio` end-to-end | Single concurrency model from HTTP→DB→browser |
| Browser | Playwright (Chromium, headless) | Rightmove's React app needs JS execution; Playwright handles waits + lifecycle cleanly |
| Database | PostgreSQL 15 via `asyncpg` | Source of truth + queue + scheduler in one |
| Task queue | Built on `LISTEN/NOTIFY` | Removes Celery+Redis; lower op surface |
| Object storage | MinIO | S3-compatible, self-hosted, free |
| Geocoding | Postcodes.io | Free, fast (~600 rpm), accurate UK coverage |
| Email | SMTP + Jinja2 | Plain SMTP works with IONOS / Gmail / Outlook; templates render the badge matrix |
| Container | Docker Compose | One file describes the production topology |
| CI/CD | GitHub Actions → IONOS VPS | Lint+unit+integration on PR; self-gated deploy on merge |

---

## Engineering Decisions 

### 1. Custom task queue on `LISTEN/NOTIFY`

`db/property_state_v2.py` and `workers/postgres_worker.py`. Tasks are rows; workers claim with:

```sql
UPDATE property_state
SET scrape_status = 'pending', last_checked_at = now()
WHERE property_id = $1
  AND scrape_status IN ('idle', 'failed')
RETURNING *;
```

A successful `RETURNING *` is the lock. `LISTEN`/`NOTIFY` wakes idle workers immediately, so latency stays low without polling. Crash recovery is a single periodic UPDATE that resets `pending` rows older than 30 minutes back to `failed` with `retry_count + 1`. The deploy can be killed mid-batch and re-pick up cleanly on the next start.

### 2. Two-phase hash-based scraping

`scraper/services/scraper_service.py`.

**Phase 1** loads each search page, extracts every result card's `(property_id, url, price, status)`, computes a SHA-256 over `{price, status}`, and either inserts a new row in `property_state` or resets an existing row to `idle` *only if* its hash changed:

```python
scrape_hash = compute_scrape_hash_from_card(price, status)
# Phase 1 then: insert | reset-to-idle-if-hash-changed | skip
```

**Phase 2** picks up `idle` and `failed` rows (capped retries, exponential backoff), loads the full detail page, and lets the database's `has_changes()` decide whether to actually write a snapshot. The Phase-2 hash-equality short-circuit was deliberately *removed* after we found it could mask legitimate "badge appeared/removed" transitions — `has_changes()` against the last snapshot is the single source of truth.

### 3. Immutable snapshot history

The `properties` table never UPDATEs property data — every meaningful change is a new row. `has_changes(property_id, new_data)` in `db/database.py` compares against the latest row on the tracked fields:

```
price | offer_type_id | status_id | reduced_on
```

Properties carry a `status_extraction_failed` flag so a *failed* extraction (rare) is never confused with a genuine "no badge" state — that distinction is what turned a previously-undetectable badge-removal transition into a tracked snapshot.

### 4. Page Object Model

`scraper/pages/` encapsulates selectors and interactions. A `SearchResultsPage.get_property_cards()` returns typed tuples; `PropertyDetailPage.extract_details()` delegates to `property_parser.extract_property_details()`. Each page object also owns its own removed/off-market detection, which is now centralised in `scraper/utils_pom/page_signals.py` after we found the duplicated implementation was the root cause of a recurring false-positive bug (see *Lessons learned*).

### 5. Single source of truth for badge categorisation

`workers/email/models.py` defines a `Badge` enum and a `PropertySnapshot.primary_badge` property. The email subject line, the in-body Summary block, and the per-card badge precedence all derive from the same property — they cannot disagree. Sold STC and Under Offer outrank a price-change badge in the primary, because once a property is sold its price movement is informational, not actionable.

### 6. Authoritative "is this a real property page?" helper

`scraper/utils_pom/page_signals.py:has_property_details(page)`. Priority order, most reliable first:

1. `window.__PAGE_MODEL.data` parsed; arrays of >50 entries imply a real property graph.
2. Legacy `window.PAGE_MODEL.propertyData.id` for any older pages still served.
3. Current DOM selectors (`primaryPrice`, `itemprop="streetAddress"`, status lozenge).
4. `document.body.innerText.length > 3000` as a last-resort sanity check against future selector renames.

Removed-detection short-circuits to "not removed" the moment any of those say "live page", so cookie banners and footer copy with removal-shaped words can never falsely flag a SOLD STC listing as removed.

---

## Quality & CI/CD

- **445+ unit tests** in `tests/unit/`, pytest + pytest-asyncio, deterministic mocks.
- **Integration tests** spin up Postgres in-job and exercise the real DB layer.
- **E2E** runs Playwright against a sandbox URL — nightly, not per-PR.
- **CI** (`.github/workflows/ci.yml`): every PR runs `Linting`, `Unit Tests`, `Integration Tests`. Concurrency cancels superseded runs; `paths-ignore` skips docs/markdown changes.
- **Deploy** (`.github/workflows/deploy-production.yml`): triggers on `push: main`, runs its **own** unit-test job as a gate, then SSHes to the IONOS VPS, transfers the tree with rsync, runs Alembic migrations inside a container, rebuilds images, and rolls the stack. Decoupled from CI — no fragile `workflow_run` chain.

---

## Quick Start

```bash
git clone <repo-url> && cd movePaser
cp .env.example .env  # fill in DB / SMTP / MinIO secrets
docker-compose up -d
python trigger_scraper.py  # enqueue a scrape; worker picks it up
docker logs rightmove_worker --follow
```

Tests:

```bash
pip install -r requirements-test.txt
pytest tests/unit/ -q                       # 445+ unit tests, ~5s
pytest tests/integration/ -q                # requires Postgres
```

Common operational commands:

```bash
python trigger_scraper.py                   # run scraper now
python trigger_geocoding.py                 # backfill geocodes
python trigger_email_notification.py --minutes 1440
python manage_scheduler.py list             # show cron-style schedules
```

---

## Project Structure

```
movePaser/
├── scraper/
│   ├── pages/                       # Page Object Model (search + detail)
│   ├── services/                    # ScraperService, state/scrapes services
│   ├── utils_pom/                   # page_signals, hash_utils, url_utils
│   └── property_parser.py           # detail-page extraction
│
├── db/
│   ├── database.py                  # asyncpg connection + property snapshots
│   ├── property_state_v2.py         # two-phase scrape state machine
│   ├── property_scrapes.py          # per-attempt audit trail
│   └── migrations/                  # Alembic
│
├── workers/
│   ├── postgres_worker.py           # LISTEN/NOTIFY task runner
│   ├── scheduler.py                 # in-DB cron
│   ├── task_handlers.py             # scraper/geocoding/email/image dispatch
│   ├── email/
│   │   ├── models.py                # Badge enum + summarize_badges()
│   │   ├── notification_service.py  # subject + recipients
│   │   ├── template_service.py      # Jinja2 renderer
│   │   └── templates/               # property_card.html + base.html
│   └── geocoding/
│       ├── services.py              # GeocodingService
│       ├── api_client.py            # Postcodes.io bulk client
│       └── repositories.py          # PlaceRepository, AddressRepository
│
├── tests/                           # unit | integration | e2e
├── .github/workflows/               # ci.yml + deploy-production.yml
├── docker-compose.yml | Dockerfile
└── docs/                            # operational guides (deploy, scheduler, ...)
```

---

## Documentation Index

| Topic | File |
|---|---|
| Deploy to IONOS VPS | [docs/IONOS_DEPLOYMENT.md](docs/IONOS_DEPLOYMENT.md) |
| Scheduler usage | [docs/SCHEDULER_GUIDE.md](docs/SCHEDULER_GUIDE.md) |
| Email/SMTP setup | [docs/IONOS_EMAIL_CONFIGURATION.md](docs/IONOS_EMAIL_CONFIGURATION.md) |
| Email badge logic | [docs/EMAIL_BADGE_LOGIC.md](docs/EMAIL_BADGE_LOGIC.md) |
| Database schema | [db/README.md](db/README.md) |
| Worker system | [workers/README.md](workers/README.md) |
| Backups | [docs/DATABASE_BACKUP_RESTORE_GUIDE.md](docs/DATABASE_BACKUP_RESTORE_GUIDE.md) |
| Project history | [DEVELOPMENT.md](DEVELOPMENT.md) |

---

## Lessons learned (real bugs, real fixes)

Each item below was a real production bug, traced to root cause, fixed, and guarded by a regression test:

- **Two parallel implementations of "is removed"** drifted apart. The scraper service called `PropertyDetailPage.is_removed()` *before* `extract_details()`, so a fix to the parser-side check did nothing. Resolution: extract `has_property_details()` into `scraper/utils_pom/page_signals.py` and have both callers use it. The duplication is what allowed the bug.
- **Email Summary line miscount** vs card badges, because the subject counted by raw `change_type` while badges applied extra logic. Resolution: a single `summarize_badges()` derived from a `primary_badge` property — the subject, body Summary, and card render all read from the same model.
- **The change-detection short-circuit hid badge transitions**. Phase 2 compared the new content hash to `property_state.scrape_hash`, but Phase 1 *overwrites* that hash with the latest card state — so legitimately "badge appeared, then was removed" sequences could be silently swallowed. Resolution: drop the short-circuit; `has_changes()` against the last snapshot is the only authority.

---

## What I'd improve next

Honest priorities, given more time:

- **Split `db/database.py`** (~1,300 lines, ~50 methods) into focused repositories matching the existing `workers/email/` and `workers/geocoding/` patterns. Today it's the project's heaviest "god class" — works fine, but tests would be cheaper and changes would be lower-risk.
- **Replace `print()` with `structlog`** end-to-end. Logging is currently functional but unstructured; correlation IDs and level-based filtering would pay off on the IONOS box.
- **Add a small "page version" probe** that diffs scraped DOM signals against a recorded baseline once a day, so a Rightmove DOM rename triggers a Slack ping before it triggers a wave of false-positive removals (see *Lessons learned* — that's exactly how the recent SOLD-STC bug surfaced).
- **Bot-resilience layer**: when a detail-page scrape returns less data than the scraper saw an hour ago, treat as a transient failure with backoff instead of writing a snapshot. Easier to add now that `has_property_details()` is the single gate.
- **Self-host the e2e nightly** against a tiny fixture page rather than the live site, so CI doesn't depend on Rightmove's uptime.

---

## License

MIT. See [LICENSE.md](LICENSE.md).
