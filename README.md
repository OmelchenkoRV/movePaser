# Rightmove Property Monitor

> A production property scraper and change-tracking system for Rightmove.co.uk — built around a custom PostgreSQL task queue, two-phase hash-comparison scraping, immutable snapshot history, and a self-gated CI/CD pipeline.

![python](https://img.shields.io/badge/python-3.12-blue)
![postgres](https://img.shields.io/badge/postgres-15-336791)
![playwright](https://img.shields.io/badge/playwright-chromium-2eaa4a)
![tests](https://img.shields.io/badge/tests-460%20unit-success)
![ci](https://img.shields.io/badge/ci-github%20actions-2088ff)

The system scrapes configurable Rightmove search URLs, normalises property data into a hierarchical geographic schema, only writes a snapshot when something actually changed, geocodes addresses to enrich partial postcodes, and emails interested users when a property they're watching changes. It runs unattended via a built-in PostgreSQL cron-style scheduler, ships to an IONOS VPS over GitHub Actions, and survives Playwright/browser crashes mid-batch.

---

## Highlights

- **Custom task queue on PostgreSQL `LISTEN/NOTIFY`** — no Celery, no Redis. Atomic claim semantics with `FOR UPDATE SKIP LOCKED`, exponential backoff, crash recovery, and a built-in cron-style scheduler. One fewer dependency to operate.
- **Two-phase hash-based scraping** — Phase 1 discovers URLs and hashes each search-result card; Phase 2 only fetches detail pages whose card hash changed. Cuts detail-page traffic by ~10× and keeps the scraper polite.
- **Immutable snapshot history** — the `properties` table is append-only. A new row is written only when meaningful fields differ from the latest snapshot, giving a full audit trail of price drops, status changes, and re-listings.
- **Hierarchical places, recursive-CTE friendly** — county → town → locality → postcode in one self-referential table, backfilled from coordinates via Postcodes.io. Geographic queries are clean.
- **460 unit tests, PR-gated CI, self-gated deploy** — GitHub Actions runs lint + unit + integration on every PR; the production deploy workflow has its own unit-test gate before SSH-deploying via Docker Compose. E2E runs nightly on schedule, not on every PR, to keep Actions minutes under control on the free plan.
- **Per-property watchdog with restart** — every detail-page scrape is wrapped in an `asyncio.wait_for(..., 120s)`. On timeout, the property is marked failed, the Playwright browser is restarted (the tab is poisoned), and the loop continues with the next property — silent Playwright hangs can't take the whole batch down.
- **Nightly database housekeeping** — a `cleanup` task type runs at 03:00 against a retention policy in code (`workers/task_handlers.py::RETENTION`). Walks `task_queue`, `property_scrapes`, `processed_events`, `sent_notifications`, `user_notifications`, and `email_batches`; each step runs in its own transaction so one failure doesn't roll back the rest.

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

### 7. Scope-aware status lozenge scan

`scraper/property_parser.py::get_status`. The detail page renders the main listing's status badge *and* per-card badges from the "Recently sold & under offer — See similar nearby properties" widget; a naive document-wide selector scan misattributes a sidebar card's `SOLD STC` to the main property. The current implementation runs in JS: it finds every lozenge candidate (`span.ksc_lozenge`, `span[data-testid^="property-tag-"]`, …), walks each one's ancestors, and discards anything inside a `<section>/<aside>` whose heading text matches `Recently sold / Similar nearby / Sold prices` or whose ancestor class/id/`data-testid` matches `nearbysold / similarprop / recentlysold / relatedlistings`. The scan returns *all* surviving candidates so Python can pick the first one whose text matches a known status — listings render `NEW HOME` *and* `SOLD STC` side-by-side, and stopping at the first lozenge silently downgrades the page to "no badge".

### 8. Nightly cleanup with policy in code

`workers/task_handlers.py::cleanup_handler` plus `scheduled_tasks` row `nightly_cleanup_03:00`. Retention windows live in a Python `RETENTION` dict, not in the scheduled task's JSONB payload, so policy changes are PR-reviewed and unit-tested alongside the SQL. Each table gets its own DELETE/UPDATE in its own transaction; per-step results bubble up as `{'affected_rows': N}` or `{'error': '...'}`. Heaviest grower is `email_batches` (full HTML per email) — capped at 90 days; `user_notifications.email_batch_id` is `ON DELETE SET NULL` so the per-user delivery audit row survives even when the HTML drops. `task_chains.parent_task_id` is `ON DELETE CASCADE` (migration `004`) so leaked chain rows from crashed tasks can't permanently block the cleanup.

### 9. Audit-feed parity for non-success scrape outcomes

`scraper/services/scraper_service.py`. Both the per-property watchdog timeout and the Playwright crash-phrase path (`Target crashed`, `Page crashed`, `Target closed`, `Browser closed`) write a `property_scrapes` row in addition to flipping `property_state.scrape_status`. Previously only the success path persisted; *"what failed today?"* SQL returned 0 rows even on days with crashes and timeouts, making post-mortem impossible. With parity, the audit feed groups cleanly by message — `Scrape timeout (>120s) - watchdog` vs `Target crashed` — and the difference between page-side fragility and our timeout policy is visible at a glance.

### 10. Crash-phrase short-circuit in `extract_property_details`

Every `await page.query_selector` / `await page.evaluate` inside the parser sat under its own `except Exception` that swallowed and continued. When Playwright's `Target crashed`, that meant ~20 lines of identical error logs per property as each selector attempt failed against a dead tab. Helpers (`get_text`, `get_status`, `get_description`, `get_added_on`, `get_reduced_on`, `get_size`, `get_tenure`, `get_council_tax_band`) now check `_is_crash(e)` and re-raise so the outer service handler restarts the browser immediately — one propagated `Target crashed` line per failure instead of twenty.

---

## Quality & CI/CD

- **460 unit tests** in `tests/unit/`, pytest + pytest-asyncio, deterministic mocks.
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
pytest tests/unit/ -q                       # 460 unit tests, ~5s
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
│   └── property_scrapes.py          # per-attempt audit trail
│
├── alembic/
│   └── versions/                    # 001-004: hierarchy, cleanup schedule, FK CASCADE
│
├── workers/
│   ├── postgres_worker.py           # LISTEN/NOTIFY task runner
│   ├── scheduler.py                 # in-DB cron
│   ├── task_handlers.py             # scraper/geocoding/email/image/cleanup dispatch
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
- **Sidebar widget lozenges misattributed to the main listing**. Two active Reading properties shipped emails badged `SOLD STC` / `UNDER OFFER` because `get_status()` used broad selectors (`span[class*="sold"]`, `*[class*="propertyStatus"]`) and substring keyword matching, both of which matched the "Recently sold & under offer — See similar nearby properties" widget. Resolution: drop the broad selectors, use exact-phrase matching for the canonical status set, and run the lozenge scan inside JS with an ancestor walk that excludes any candidate inside a similar-properties subtree (decision #7).
- **`NEW HOME` lozenge ordering produced spurious `BACK TO MARKET` emails**. After the scope-aware scan landed, the JS returned the *first* lozenge it found. Listings render `NEW HOME` first and `SOLD STC` second, so the parser recorded `status=NULL`, change-detection saw `previous_status=SOLD STC` → `status=NULL`, and `is_back_to_market` fired. Resolution: return *all* surviving candidates from the JS scan; Python picks the first one whose text matches the canonical status set.
- **Address cross-town merge ("Lincoln Road" Reading → Stevenage)**. A new Reading listing parsed with a partial postcode (`RG2`) which the parser correctly leaves as `NULL`; the address lookup then fell through to a "single canonical row" fallback in `get_or_create_address` and silently merged the property into the only existing `Lincoln Road` row, which happened to be in Stevenage. Resolution: the fallback now requires the canonical row's `places.name` to appear as a whole token in the new `full_address` before merging. Cross-county merges fail the check and a fresh row is created.
- **Obfuscated CSS classes rotated mid-deploy and ate the description field**. The four `data-testid` + obfuscated-class selectors for the description block all missed on a freshly-listed property; the email shipped with an empty body. Resolution: add a heading-based JS fallback (`<h3>Description</h3>` then walk siblings for a >80-char text block) and a `__PAGE_MODEL.data` walk for `description`/`text`/`summary` pointers. Selectors first, structural fallbacks second.
- **Non-success scrape outcomes were invisible to SQL**. Watchdog timeouts only updated `property_state.scrape_status`; the same applied to `Target crashed`. `SELECT * FROM property_scrapes WHERE scrape_status='failed' AND scraped_at > now() - interval '7 days'` returned zero rows on days when both had fired. Resolution: write a `property_scrapes` row from both paths so the audit feed groups cleanly by error category (decision #9).
- **Nightly cleanup blocked by orphaned `task_chains` rows**. The first cleanup run logged `FAILED — task_chains_parent_task_id_fkey ... Key (id)=(312) is still referenced from table "task_chains"`. Tasks that crash before `handle_task_completion()` leak their chain row, and the FK with no `ON DELETE` clause turns them into a permanent block. Resolution: migrate the FK to `ON DELETE CASCADE` (Alembic `004`). Per-step transaction isolation in the handler meant only this one step rolled back; the other six tables purged cleanly.

---

## What I'd improve next

Honest priorities, given more time:

- **Split `db/database.py`** (~1,300 lines, ~50 methods) into focused repositories matching the existing `workers/email/` and `workers/geocoding/` patterns. Today it's the project's heaviest "god class" — works fine, but tests would be cheaper and changes would be lower-risk.
- **Replace `print()` with `structlog`** end-to-end. Logging is currently functional but unstructured; correlation IDs and level-based filtering would pay off on the IONOS box.
- **Add a small "page version" probe** that diffs scraped DOM signals against a recorded baseline once a day. The scope-aware status scan and the heading-based description fallback (decisions #7, partly the description fix in *Lessons learned*) cover today's known rotations, but a probe would catch the *next* rotation before it triggers a wave of false-positive emails. Today the audit feed (decision #9) makes that detectable in SQL after the fact; a probe would make it preventable.
- **Bot-resilience layer**: when a detail-page scrape returns less data than the scraper saw an hour ago, treat as a transient failure with backoff instead of writing a snapshot. Easier to add now that `has_property_details()` is the single gate.
- **Self-host the e2e nightly** against a tiny fixture page rather than the live site, so CI doesn't depend on Rightmove's uptime.

---

## License

MIT. See [LICENSE.md](LICENSE.md).
