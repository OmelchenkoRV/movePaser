# Rightmove Property Monitor

> A production property scraper and change-tracking system for Rightmove.co.uk — built around a custom PostgreSQL task queue, two-phase hash-comparison scraping, immutable snapshot history, and a self-gated CI/CD pipeline.

![python](https://img.shields.io/badge/python-3.12-blue)
![postgres](https://img.shields.io/badge/postgres-15-336791)
![playwright](https://img.shields.io/badge/playwright-chromium-2eaa4a)
![tests](https://img.shields.io/badge/tests-1993%20unit%20%2B%20412%20integration-success)
![ci](https://img.shields.io/badge/ci-github%20actions-2088ff)

The system scrapes configurable Rightmove search URLs, normalises property data into a hierarchical geographic schema, only writes a snapshot when something actually changed, geocodes addresses to enrich partial postcodes, emails interested users when a property they're watching changes, and values a house from what similar houses near it sold for (HM Land Registry sales, EPC floor areas, the UK House Price Index). It runs unattended via a built-in PostgreSQL cron-style scheduler, ships to an IONOS VPS over GitHub Actions, and survives Playwright/browser crashes mid-batch.

---

## Highlights

- **Custom task queue on PostgreSQL `LISTEN/NOTIFY`** — no Celery, no Redis. Atomic claim semantics with `FOR UPDATE SKIP LOCKED`, exponential backoff, crash recovery, and a built-in cron-style scheduler. One fewer dependency to operate.
- **Two-phase hash-based scraping** — Phase 1 discovers URLs and hashes each search-result card; Phase 2 only fetches detail pages whose card hash changed. Cuts detail-page traffic by ~10× and keeps the scraper polite.
- **Immutable snapshot history** — the `listing_snapshots` table is append-only. A new row is written only when meaningful fields differ from the latest snapshot, giving a full audit trail of price drops, status changes, and re-listings.
- **Hierarchical places, recursive-CTE friendly** — county → town → locality → postcode in one self-referential table, backfilled from coordinates via Postcodes.io. Geographic queries are clean.
- **1,993 unit and 412 integration tests, PR-gated CI, self-gated deploy** — GitHub Actions runs lint (ruff) + unit + integration on every PR; the production deploy workflow has its own unit-test gate before SSH-deploying via Docker Compose. E2E runs nightly on schedule, not on every PR, to keep Actions minutes under control on the free plan.
- **Per-property watchdog with restart** — every detail-page scrape is wrapped in an `asyncio.wait_for(..., 120s)`. On timeout, the property is marked failed, the Playwright browser is restarted (the tab is poisoned), and the loop continues with the next property — silent Playwright hangs can't take the whole batch down.
- **Nightly database housekeeping** — a `cleanup` task type runs at 03:00 against a retention policy in code (`workers/task_handlers.py::RETENTION`). Walks `task_queue`, `listing_scrapes`, `processed_events`, `user_notifications`, `email_batches` and `push_log` (90 days); each step runs in its own transaction so one failure doesn't roll back the rest.
- **Daily freshness audit** — a lightweight HTTP-only `freshness_audit` task runs at 08:00, walks the 1,500 oldest `completed` properties (skipping already off-the-market ones), which covers all of them every day, parses Rightmove's SSR `__PAGE_MODEL`, and re-queues for Phase 2 anything showing a removal banner or price/status drift vs the latest snapshot. Closes the gap where Phase 1's card-hash check stops seeing a property once it leaves the searchable pages — without this, removed and sold-STC properties stayed frozen at their last-known-good snapshot forever.
- **Watchlist check** — a `watchlist_check` task runs every 15 minutes and checks each listing of every watched house with the same plain HTTP request as the freshness audit: a watched house every 8 hours by default, hourly in a hot window, and its off-the-market listings once a day. Requests go one at a time with a random pause of up to 2 minutes between them, only from 07:00 to 21:00 London time, never within 30 minutes of the daily scrape or while any scraper task is running, and at most 300 a day. Anything that changed (price, status, removal, or an off-the-market listing back on sale) gets one targeted scrape at high priority, so the change is confirmed with the full scraper in minutes.
- **Instant pushes for watched houses** — every new snapshot of a watched house (price, status, removal, a second agent's listing, anything) is pushed to the phone at the end of the scrape that wrote it, through a self-hosted [ntfy](https://ntfy.sh) server behind Caddy with anonymous access denied. The push names the street but not the house number, and lists the house's other listings with the lowest live asking price. The daily email still carries every change, with watched houses first under a WATCHLIST badge.
- **Valuation from sold prices** — 62,000 HM Land Registry sales in the searches' postcode districts, each given its Energy Performance Certificate's floor area (98% of the last two years' house sales matched, misspelt streets and named houses included) and brought to today by the UK House Price Index for its local authority and type. `estimate_price` values a house from the sales of its type and size near it, nearer ones and its own street weighing more, and falls back to asking prices where too few sold; `offer_price` turns that and the viewing's refurbishment findings into a maximum offer. A weekly task applies each month's files within a week of their coming out.
- **Alembic-only schema** — a single consolidated baseline (`alembic/versions/012`) creates the entire current schema idempotently. The old `init_schema()` Python method (~395 lines of CREATE statements) and 16 standalone `db/migrate_*.sql` files were deleted; the dual source of truth caused repeated drift bugs (CREATE INDEX on a table the DB had dropped, etc.). Fresh databases run `alembic stamp 011 && alembic upgrade head`; production runs `alembic upgrade head` on every deploy. One place to look, one place to edit.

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

Workers subscribe via `LISTEN <channel>`; producers enqueue tasks and `NOTIFY` the channel. Claim is atomic (`UPDATE ... WHERE status = 'idle' RETURNING ...`), so the same task never runs twice. The scheduler itself is a row in `scheduled_tasks` with a `next_run_at` column, polled by the worker — cron without cron. Besides the three above, the worker runs `image`, `floorplans` and `embedding` (photo and floorplan matching), `cleanup` (nightly), `freshness_audit` (daily), `watchlist_check` (every 15 minutes) and `sold_prices_update` (weekly).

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
| Sold prices | HM Land Registry Price Paid Data + UK House Price Index | Open data (OGL v3.0), monthly files; attributed wherever shown |
| Floor areas | EPC register API (GOV.UK) | A certificate's total floor area turns a sale into £/m² |
| Email | SMTP + Jinja2 | Plain SMTP works with IONOS / Gmail / Outlook; templates render the badge matrix |
| Management API | FastAPI + uvicorn | A second container from the same image, over the same repositories as the CLIs |
| Container | Docker Compose | One file describes the production topology |
| CI/CD | GitHub Actions → IONOS VPS | Lint+unit+integration on PR; self-gated deploy on merge |

---

## Engineering Decisions 

### 1. Custom task queue on `LISTEN/NOTIFY`

`db/property_state_v2.py` and `workers/postgres_worker.py`. Tasks are rows; workers claim with:

```sql
UPDATE listing_state
SET scrape_status = 'pending', last_checked_at = now()
WHERE listing_id = $1
  AND scrape_status IN ('idle', 'failed')
RETURNING *;
```

A successful `RETURNING *` is the lock. `LISTEN`/`NOTIFY` wakes idle workers immediately, so latency stays low without polling. Crash recovery is a single periodic UPDATE that resets `pending` rows older than 30 minutes back to `failed` with `retry_count + 1`. The deploy can be killed mid-batch and re-pick up cleanly on the next start.

A deploy stops the worker with SIGTERM. The worker then claims nothing more, gives the tasks it is running up to 20 seconds to end, cancels any still running and puts them back to `pending` (`Shutdown: task #… put back to pending` in Loki), so the new worker runs them as soon as it starts, and only then closes its connections and stops the scheduler. The container's `stop_grace_period` of 30 seconds lets this finish before Docker kills the process.

### 2. Two-phase hash-based scraping

`scraper/services/scraper_service.py`.

**Phase 1** loads each search page, extracts every result card's `(listing_id, url, price, status)`, computes a SHA-256 over `{price, status}`, and either inserts a new row in `listing_state` or resets an existing row to `idle` *only if* its hash changed:

```python
scrape_hash = compute_scrape_hash_from_card(price, status)
# Phase 1 then: insert | reset-to-idle-if-hash-changed | skip
```

**Phase 2** picks up `idle` and `failed` rows (capped retries, exponential backoff), loads the full detail page, and lets the database's `has_changes()` decide whether to actually write a snapshot. The Phase-2 hash-equality short-circuit was deliberately *removed* after we found it could mask legitimate "badge appeared/removed" transitions — `has_changes()` against the last snapshot is the single source of truth.

**Targeted scrape.** A scraper task whose payload carries `listing_ids` skips Phase 1 and runs Phase 2 on exactly those listings, making a completed or failed one claimable again. It triggers neither geocoding nor a task chain, so a drifted listing can be confirmed in minutes rather than at the next daily run:

```python
await enqueue_task('scraper', {'listing_ids': ['123456789']})
```

**Watchlist check.** `workers/watchlist.py` runs every 15 minutes (schedule row `watchlist_check_15m`, Alembic `022`). Each run:

1. Does nothing, and sends no request, outside 07:00 to 21:00 London time, for 6 hours after Rightmove answered a check with HTTP 403 or 429, from 30 minutes before the daily scrape's start until 30 minutes after it, while any scraper task is pending or claimed, or once 300 requests have been made today (counted from the run results in `processed_events`). These gates are checked again before every request, so a long run stops cleanly.
2. Picks the due listings of the watched houses: completed listings whose last check is older than the house's interval (8 hours by default, 1 hour in a hot window), and off-the-market listings once a day.
3. Checks them one at a time with `check_property()`, pausing up to 2 minutes between requests. No change refreshes `last_checked_at` only. A page with neither price nor status counts as an error, not as unchanged, so a change in Rightmove's page format cannot quietly silence the watchlist. An off-the-market listing whose page is live again is marked for a scrape. Each check also stores the listing's agent from the page it read.
4. Enqueues one targeted scrape (priority 10) for every listing that changed, plus any listing of a watched house already waiting idle (for example one the freshness audit marked, or one just added with `manage_watchlist.py`), plus every live listing of a watched house with no full scrape in the last 24 hours (from `listing_scrapes`). The light check sees only price and status, so this daily full scrape is what finds a new phrase in the description. It adds about 30 browser page loads a day at the 20-house limit and does not count against the 300 requests.
5. Sends the alerts it recorded, through the push step.

An error changes no listing state: the listing stays due and is checked on the next run. Errors in a row are counted per listing (`listings.check_errors`), and from the fifth one a "checks failing" push is sent, once per listing and day; any other result sets the count back to zero. HTTP 403 or 429 is not counted against the listing: it stops the run, starts no targeted scrape, pauses every run for 6 hours and sends one "Watchlist paused" push. The daily scrape is not affected. A Grafana alert fires when no run summary has been logged for 12 active hours; the rule is in `docs/GRAFANA_LOKI_LOGGING_GUIDE.md`.

The interval schedule is not enqueued again while its previous run is pending or claimed. The settings (hours, margins, pause, cap, run length, back-off, error threshold, full-scrape age) can be overridden in the schedule row's `task_payload`, through the settings routes of the API (`watchlist_check.*`) or by hand; see `PAYLOAD_KEYS` in `workers/watchlist.py`. Grafana shows one `Watchlist check complete` or `Watchlist check skipped` line per run, with the counters or the reason.

**Watchlist pushes.** `workers/push/` runs at the end of every scraper task, targeted or daily. It finds the snapshots of watched houses written since the house was added and within the look-back (7 days by default, the setting `push.look_back_days`) that are not yet in `push_log`, records each as pending, and posts it as JSON to ntfy:

```
Watchlist: Heron Way, £360,000 → £345,000 (-4.2%)
Agent: Romans, Reading
Status: available
Reason: Waiting for a price cut
Other listings:
- Davis Tate, Reading: £360,000, available
Lowest live price: £345,000 (Romans, Reading)
```

Priority is 4 in a hot window and 3 otherwise. A removal names the status before it ("off the market (was Sold STC)"), and any agreed sale on the house adds "house under offer". Each event is sent once: a second scraper task finds its `push_log` row and sends nothing. A failed send is retried 3 times (after 2, 4 and 8 seconds) and otherwise stays pending for the next push step; a push failure never fails the scrape. Without `NTFY_TOPIC` the step logs a warning and sends nothing.

The daily email is unchanged in timing, and still includes pushed changes. Cards of watched houses come first, grouped by house, with a WATCHLIST badge beside the change badge, the watch reason, the agent and the house's other listings; the subject counts them first ("Property Updates - 2 watchlist, 3 new, 1 Sold STC"). Relists and duplicate listings found that day among the other houses follow in their own section, and a line names any watched listing whose checks keep failing.

**More change types.** A snapshot is also written when the price qualifier changes ("Guide Price" to "Offers Over") or when the set of flag phrases in the description changes: "sold at auction", "auction", "reserve", "withdrawn" and "no onward chain" (`utils/description_flags.py`; the setting `flags.phrases` changes them). Any other description edit writes nothing. The email card names the change with an OFFER TYPE badge ("OFFER TYPE: Offers Over (was Guide Price)") or a DESCRIPTION badge naming the phrase that appeared ("DESCRIPTION: SOLD AT AUCTION"), and the push says it in its title ("Watchlist: Tyle Road, description now says “sold at auction”").

**Auction listings.** An auction guide price is often well below what the house sells for, so every snapshot stores Rightmove's own auction flag as `is_auction` (`auctionOnly` in the page data, with the auction fees text as the fallback; `scraper/extractors/auction.py`). Some agents list a lot as a private sale, so a description that says it is for sale by auction ("Sale by Modern Auction", "For Sale via auction on 21st December", "Lot 147 for sale") sets the flag too (FR-3.10, `utils/auction_text.py`; Alembic `068` marks the snapshots stored before, so nothing is pushed for them); "was sold at auction in 2019" does not. The push adds "; auction" to its title and a "Sale: by auction, buyer's fees may apply" line, the house's other listings and the lowest live price say "auction" where it applies, the email card has an AUCTION badge, and the watchlist CLI, `manage_dwellings.py show` and the API name it on each listing. A listing that goes to auction, or comes off it, writes a snapshot and is pushed as "now for sale by auction" or "no longer for sale by auction". Snapshots from before the flag keep NULL until the next full scrape of the listing, which writes the value into its latest snapshot rather than a new one, so it pushes nothing (Alembic `029`).

**Matching listings to houses.** A listing is one agent's advert; a dwelling is the house. When a new listing gets its row at its first live scrape, `db/matching.py` compares it with live listings, listings off the market in the last 90 days, and every listing of a watched house:

- **Never matched:** two live listings from the same agent (an agent does not advertise one house twice), or two listings with different known house numbers (neighbours).
- **MATCH on address:** the same house number, street and postcode. The two dwellings merge: the newer one's listings move to the older one, which keeps its own details and takes those it lacks, and a watch moves with them.
- **POSSIBLE on location:** the same bedrooms, property type and street (`Tyle Rd` = `Tyle Road`), pins within about 35 m, and sizes within 5% when both are known and plausible. Neighbouring houses of one type pass this too, so it only stores evidence; a person decides with `manage_dwellings.py`.

**Sizes.** The size is read from Rightmove's own field only, with its unit, and stored in square feet (`utils/sizes.py`): from the `sizings` list of the page model, or from the info reel's SIZE field ("928 sq ft" over "86 sq m") on a page without it; "85 sq m" is stored as 915. A page whose size says "Ask agent" has no size: a room or garden size in the description is not the house's. The agent types the figure by hand, so a size is checked against the bedrooms: it must lie between 100 and 1,500 sq ft per room, counting the bedrooms and one more room, so 400 to 6,000 for three bedrooms. Anything else, such as "81 sq ft" for three bedrooms (square metres typed into the square-feet box), a figure with a digit too many, or a range for several homes, is stored as unknown with the warning `Size implausible for the bedrooms; stored as unknown`. A size is not a change that writes a snapshot, so the freshness audit writes the size it reads into the latest snapshot when it differs (`sizes_corrected` in its summary). Alembic `032` applied the bounds to the stored sizes.

Every pair is one row in `listing_matches`. Confirming a pair stores a MANUAL match and merges; rejecting it marks the pair rejected, so it is never matched again, and splits a dwelling that holds both back into houses rebuilt from the remaining matches. The house number stays with the older dwelling and the watch with the listing it was added through. Marking a pair as neighbours (`manage_dwellings.py neighbours`, status `neighbour`, Alembic `033`) does what a reject does, and more: no match through other listings merges the two houses (both matchers store it and log `Match not merged`), and each house shows the other's listings with their price and status as a comparable, in `manage_dwellings.py show`, on the email card and in the match push. A neighbour off the market shows its last price. Confirming the marked pair itself lifts the mark. A house number at the start of an address is stored as the dwelling's PAON with source `LISTING`; numbers found later (a viewing, the photos, an EPC) are set by hand with their source. Fields follow Land Registry naming (PAON, SAON) for later lookups.

**Matching by photos.** Agents describe one house differently, but they often reuse its photos. When the image task stores a photo it also stores a 64-bit perceptual hash (pHash) and the share of near-white pixels (`listing_image_hashes`). Photos of an earlier, larger gallery stay in MinIO and keep their hashes, and an unchanged listing whose gallery has grown has its photos fetched again. After the image task, `db/photo_matching.py` compares the listing's photos with those of its candidates only: bedrooms at most one apart, the same type, and the same address or the same street with pins up to 200 m apart. Agents disagree about a box room, one calling it a fourth bedroom and the next an office, so a relisted house can change its count; a pair whose counts differ never merges on photos or plans and is stored as POSSIBLE for review. Two photos match within 8 of 64 bits, each photo in one pair at most, and two listings match on 2 pairs; the share of the smaller gallery's photos that match is stored with the match and shown in the push and in `manage_dwellings.py show`. Measured on the production photos, 8 bits matched no pair of different houses, where 10, 12, 14 and 16 bits would have matched 2, 6, 19 and 65. White-canvas images (map screenshots, broadband and local area cards, floorplans, from a white share of 0.50) and hashes found in more than 5 houses (logos, placeholders) are left out. No share separates them cleanly from bright photos: of the 400 whitest stored images, 0.50 leaves out 302 maps, cards and drawings and 25 bright rooms, and lets in 26 maps and drawings between 0.38 and 0.49. A photo match is stored as MATCH by PHOTO_HASH and merges the two houses; with different known house numbers, or between two live listings of one agent (FR-4.4), it is stored as POSSIBLE for review instead. So is a match where fewer than half the photos compared match (`photo.merge_min_share`), unless the final check below finds the plans' rooms and the photos of the rooms agree: wide shots of a street are reused across neighbours, and two terraced houses with one house between them once merged on two shared aerial photos, 2 of 19. The share alone cannot tell that from one house whose photos were taken again, which also matched 2 of 19, so both go to `manage_dwellings.py possible`. `manage_photos.py low-share` lists the merges made below the share before this rule, for review. A match with a watched house is pushed at once, as one push: the new listing's own "new listing" push is folded into it. The thresholds are settings (`photo.*`, see the settings routes below) with their defaults in `db/repositories/photos.py`, beside the switch `PHOTO_MATCHING_ON`, on since the white-canvas share was checked against the whitest stored images (`manage_photos.py whitest`). `manage_photos.py compare` and `match` work by hand as well.

**Floorplans.** Rightmove keeps a listing's floorplans apart from its gallery, in the page data's `floorplans` list. The scraper reads it at every full scrape (`scraper/extractors/floorplans.py`), and the daily freshness audit reads it from the page it already fetches; either queues a `floorplans` task for the plans not stored yet (`floorplans_queued` in the audit summary). The task stores each image in MinIO under `floorplans/<listing_id>/<file name>`, apart from the photos so no photo code reads it, and records it in `listing_floorplans` with the URL it came from (Alembic `034`). Rightmove names the file by its content, so a plan uploaded again is not stored twice. With each plan the task stores the map of its wall lines (`utils/floorplan_walls.py`, Alembic `035`), because plans are compared by their drawing, not their colours or their file: the image is turned to greyscale, cropped to its walls (an agent's logo, a caption or a compass is a separate, smaller shape and is left out), scaled to 128 x 128, and the pixels darker than 90 of 255 are the walls. Room fills are lighter than that, so a coloured plan and a black-and-white one of the same house give the same map. Two maps compare by how well their slightly blurred lines overlay: 1.00 for the same drawing. `manage_photos.py compare` shows it for two listings, and `manage_photos.py floorplan-walls` maps plans stored without one. A plan drawn in lines lighter than 90 maps as empty and matches nothing; that command counts them. `manage_photos.py floorplans` reads the floorplans of listings the audit does not reach, those off the market in the last 90 days or of a watched house, one page every 2 to 4 seconds; removed listings' pages, served with HTTP 410, still list theirs.

**Floor area from the floorplan.** The agent types a listing's size by hand and sometimes counts a garage in it, so the task also reads the floor area printed on each plan with Tesseract OCR (`utils/floorplan_area.py`, Alembic `037`), in the worker's image: "TOTAL FLOOR AREA : 874 sq.ft. (81.2 sq.m.) approx.", "Total area: approx. 81.2 sq. metres", "Approximate Gross Internal Area = 81.2 sq m / 874 sq ft". A gross internal area counts before a total, and an "Approximate Area" before a bare "Total", which may include a garage. OCR breaks small grey figures (² read as "?" or "*", a unit or digit lost), so two figures after the label where one is 10.764 times the other are taken as the total in both units, whatever units OCR read; otherwise the square feet and square metres must agree within 5%, unless only one of them is a plausible size. Each plan is read in up to three passes, as it is, enlarged twice over, and enlarged in black and white: the first total confirmed in both units wins, and a total read in one unit only counts when the passes agree. On 387 production plans this took the totals from 60 to 161. A plan with no total gets the sum of its rooms' metric sizes ("3.20m x 2.90m", a garden or garage left out), a lower figure stored as `ROOMS` rather than `TOTAL`. A listing's printed total is preferred to the agent's size wherever the location rule compares sizes (FR-4.14), but only when every one of its plans printed a total and they agree within 2%, or when its largest stands for the whole house: GIRAFFE360 draws some houses one floor per image, each with its own "Approximate total area", and the largest of those is one floor, unless it is the sum of the others (Floor 0 481 ft², Floor 1 427 ft², the house 908 ft²) or two plans or more print it and the rest print nothing or less (the house's plan twice, and an outbuilding's). GIRAFFE360 also draws a house with a garage or outbuilding as a plan of each floor, of the house, of the garage and of all the buildings (368, 334, 702, 152 and 854 sq ft): when five plans or more add up so, the house's plan gives the size and the largest the size with the parts printed apart. A rooms' sum is shown, never compared. `manage_photos.py floorplan-areas` reads plans stored before this, lists those that gave no figure with what OCR read about an area, and ends with how the printed totals compare with the agents' sizes; `compare` shows each listing's areas.

**Living area.** Most plans count everything they draw in their total, an integral garage and a porch too ("Total floor area 109.5 sq.m." with a 12.5 m² garage), while an EPC or a surveyor counts the living space only. So each plan also gets `living_area_sqft`: its floor area less the rooms it names as a garage or porch (FR-7.21), each by its dimensions (Alembic `043`), or less the garage's own area where the plan prints one ("Garage Area 201 sq ft", walls and store included; `area_garage_sqft`, Alembic `044`). PostgreSQL works it out from the area and the rooms, so reading either again updates it. A plan that states its total without the garage, by printing the garage's own area after it ("Garage 152 ft²", as GIRAFFE360 does) or saying "excluding garage", is marked `area_excludes_garage`, so the garage is not taken off twice, while one that says "(Including Garage)" counts it whatever it prints after; a rooms' sum never counts a garage. `living_area_exact` is false when a garage or porch had no dimensions to take off (the living area is then too high by it), and the living area is unknown while the rooms are not read, or when a plan with a garage was read before revision 043: `manage_photos.py floorplan-areas --garage-unknown` reads those again. Where the location rule compares sizes (FR-4.14), a listing whose plans give its size offers its total, its living area and, when the plan states the total without the garage and prints the garage's area ("Approximate Area = 935 sq ft / Garage = 268 sq ft / Total = 1203 sq ft"), the total with the garage; a plan that prints the house's area, then the parts it leaves out and a total with them ("Approximate Area = 814 sq ft / Outbuilding = 357 sq ft / Total = 1171 sq ft", as RICS IPMS 2 plans do for outbuildings and space of limited headroom) offers that total instead (`area_with_parts_sqft`, Alembic `045`); two listings agree when any of their figures are within 5%: two plans of one house agree on their totals, a plan that counts a garage agrees by its living area with an agent who does not, and a plan that leaves it out agrees with an agent who counts it. `floorplan-areas` compares the agents' sizes the same way and says how many agree by the living area or the parts printed apart only.

**Rooms from the floorplan.** A house's plan keeps its rooms whoever draws it: their number, names, dimensions and where each lies. Colours, a logo, a new export or a plan drawn again change none of these, so the task also reads each plan's rooms (`utils/floorplan_rooms.py`, Alembic `040`, FR-7.21), to compare plans by them next. Tesseract reads the image as scattered text with the box of every word. A line is a room's name when one of its words is, or nearly is, a room word, allowing for OCR's misreadings ("3EDROOM", "SONSERVATORY"); the room's kind is the same whatever the firm calls it (a lounge, a living room and a sitting room are all `living`), and its number comes from "Bedroom 2" or "Bedroom Two". Its dimensions are read from the name's line and up to three lines under it, in metres when the plan prints them (a dropped decimal point, "340m", is 3.40 m) and else from feet and inches. Its place is the centre of its name across the box the wall map crops the plan to, so a margin or a logo moves nothing, and its floor comes from the plan's headings ("GROUND FLOOR", "Floor 1"): side by side, the nearest across; one above another, on the side the firm prints them. A block summing up each floor's area over the drawing ("Ground Floor Area 390 sq ft") is no heading: it once put every room of 170147915's three-storey plan on its second floor. A store too small for the word is read from "St" or "Cpd" alone. Each plan's rooms are stored as a JSON array in `listing_floorplans.rooms`, empty when it names none. On 387 production plans, 371 named two rooms or more (8 the median), and on the 273 that print room dimensions, 81% of the main rooms got theirs; a plan takes about 2.4 seconds. `manage_photos.py floorplan-rooms` reads plans stored before this and ends with how many rooms were read, with their dimensions, and by kind; `compare` shows each plan's rooms, floor by floor.

**The final check before a merge.** Photos alone mislead: neighbours share street and aerial shots, and houses built to one specification look alike room by room, mirror-image semi-detached houses as much as one house photographed again. So photo matching and floorplan matching both decide by `db/merge_check.py` (FR-7.20): a blocked pair is held back; plans whose rooms differ hold the pair back however many photos match (plots of one development share their marketing photos, not their plans); tier 1 matching at least half the photos merges, even when the plans agree only mirrored, since a plan can be drawn wrong and one house's photos of its rooms are not its neighbour's; plans that agree only mirrored hold back anything less, as likely neighbours; and plans whose rooms agree, laid out the same way, merge when tier 2 finds the photos of the rooms alike too: the second pair of the photos tier 1 did not pair reaches `embedding.min_similarity` (0.85; of 13 one-house pairs tier 1 could not merge, 11 reached it, and terraced neighbours sharing two aerial shots reached 0.72 on their other photos). Shared shots are identical copies, which tier 1 pairs, so they never count as photos of rooms. Without plans on both sides, or plans without dimensions, FR-7.6 decides as before. A floorplan match that passes is stored as MATCH by FLOORPLAN and merges the houses, and a POSSIBLE stored before becomes a MATCH and is pushed again. Since tier 2 needs the photos' vectors, the embedding task runs photo and floorplan matching again once a listing's photos have theirs. `compare` and `floorplan-match` show what the check decides and why.

**Plans compared by their rooms.** Floorplan matching also compares two candidates' plans by their rooms (`utils/room_comparison.py`, Alembic `041`, FR-7.22), because a plan drawn again by another firm keeps the surveyor's rooms but not its lines: 90700293 and 95066502, one house, overlay at 0.76 yet share four rooms to the centimetre. Rooms pair when they are of one kind, on one floor and measure the same within 6 cm or 3%, either way round, or across floors when they agree to 2 cm (floor headings are sometimes misread), each room in one pair; rooms of one kind and floor left on both sides clash; and the paired rooms, taken two at a time on one floor of one plan, show whether one lies left of or above the other in both plans alike. Rooms that print no dimensions, often the stores, cloakrooms and bathrooms that show which way round a house is built, vote on that layout too when both plans have as many of a kind on a floor, paired in their order down the page; they never count as rooms that agree. 170147915 and 173702435, mirror-image townhouses next door to each other, measure the same in every room that prints its size, and those rooms span the house; only the two stores on the ground floor, on the other side, tell them apart. A room left over at the same place on both plans may be one room measured again by another firm or after building work, as 172169789 and 90902055, one house, measure its rooms 5 to 50 cm apart: it does not make the plans different, but still keeps them from the same. Enough rooms agreeing in the same layout is the same plan, and makes a floorplan match even when the lines overlay under `floorplan.min_overlay`. Agreeing in a mirrored layout is the house next door built as its mirror image, such as a pair of semi-detached houses: the pair is stored for review as likely neighbours and never merges. A room read on one plan only says nothing either way. The match records the rooms that agree and the verdict (`floorplan_rooms`, `floorplan_rooms_verdict`), shown in `manage_dwellings.py show` and `possible` and in the match push; `compare` lists the rooms that agree and the layout, and `floorplan-report` counts the labelled pairs by verdict. `floorplan-match --apply` compares the pairs stored before. On production on 27 November 2026, all 43 one-house pairs whose plans print room dimensions were judged the same (6 rooms agreeing, the median) and none mirrored or different.

**Which rooms open into which.** A "2+1", the third bedroom reached only through the second, sells £15,000 to £25,000 under an ordinary three-bedroom house, and an agent often calls it three bedrooms all the same. The plan shows it, so each plan is sent to Claude Haiku through the Claude API for its room graph (FR-7.23, `utils/floorplan_graph.py`, Alembic `061`, `listing_floorplans.room_graph`): the rooms of each floor, named uniquely, and the pairs one walks directly between, by a door or an opening, as drawn, in a JSON schema the answer must follow; with the bedrooms the model reads as reached only through another, and how sure it is. Claude Sonnet reads the plan again when Haiku is unsure, when the bedrooms Haiku's links leave reached only through bedrooms are not the ones it named, when Haiku finds any such bedroom, or when its answer cannot be used; its reading is kept, with Haiku's first. Every walk-through rests on Sonnet's reading because each takes £25,000 off a valuation: of the first four Haiku found that could be checked on the plan, three were a door onto a narrow landing beside a bedroom read as one into it. The walk-through bedrooms stored are worked out from the links (a bedroom whose links, a cupboard's, wardrobe's or en-suite's aside, all go to bedrooms), and `house_condition` reads one on any plan of the house as the layout `two_plus_one`, its phrase "plan: Bedroom 3 through Bedroom 2" (FR-12.15). Image processing could not do this: on 387 sample plans only 55 split cleanly into rooms, as many firms draw inside walls as thin lines, like a door's swing, and a door missed joins two rooms, which is just what fakes a 2+1 or hides one; on 24 of those plans Haiku and Sonnet agreed on every bedroom's way in (December 2026). The floorplan task reads each new plan's graph with `ANTHROPIC_API_KEY` set (a Claude Console key; Max and Ultra plans include monthly API credits) and stores the plan without one otherwise; `manage_photos.py floorplan-graphs` reads the plans stored without a graph, those of listings on the market first (`--listing` a listing's again, `--all` every plan, `--dry-run` stores nothing), lists the walk-through bedrooms it found, a listing's once however many copies of its plan, and says what the run cost at list prices; `--dry-run` alone sends nothing to Claude and says how many plans are left and what they would cost at what the plans read so far cost: under $0.001 a plan with Haiku, about $0.008 where Sonnet reads it again.

**Photo embeddings for tier 2.** Tier 1 misses photos an agent took again, edited or AI-staged, so each stored photo also gets an embedding from DINOv2 ViT-S/14 (FR-7.8): 384 numbers, unit length, that place the same room or frontage close together from another angle, compared by cosine similarity with pgvector (Alembic `038`, `listing_image_embeddings`). When the image task has hashed new photos it queues an `embedding` task for the listing. That task reads the photos tier 1 hashed, less white-canvas images, from MinIO and hands them to a child process (`workers/embed_child.py`) that loads ONNX Runtime and the model, embeds the batch on 3 CPU threads and exits: the model never shares a process with the browser, and its memory is freed after each batch (FR-7.12, NFR-12). The model is the ONNX export published as `onnx-community/dinov2-small`, 88.5 MB, which the Docker image downloads at a pinned revision and checks by its SHA-256. `manage_photos.py embed` embeds the photos stored before the task existed, 64 to a child process.

**Comparing embeddings.** `db/embedding_matching.py` compares two listings' photos by the cosine similarity of their embeddings, computed by pgvector (FR-7.9): the photos tier 1 compares, less any without a vector, paired most similar first with each photo in one pair, as tier 1 pairs its hashes. Two listings match on embeddings when 2 photo pairs pass a threshold (FR-7.10), so a pair of listings scores the similarity of its second photo pair; it is also scored for the photos tier 1 did not pair, those taken again or edited, which tier 2 is for. The threshold, `embedding.min_similarity` (0.85), was set from labelled pairs: `manage_photos.py embed-report` scores them, as `floorplan-report` does for plans: pairs in one house, split by whether tier 1 merges them, pairs set apart by hand, candidates whose house numbers differ, and those not labelled. It lists the one-house pairs tier 1 is short on that score lowest, the different houses that score highest, with their agents, and how many one-house pairs score above the highest pair of different houses. `compare` shows the two listings' tier 2 pairs, their second pair and what tier 2 would store.

**Tier 2 matches, for review.** A score shows that two houses look alike, not that they are one: houses built to one specification, mirror-image neighbours among them, score as high as one house photographed again. So a match by embeddings alone is stored as POSSIBLE by PHOTO_EMBEDDING with its score (`listing_matches.embedding_score`, Alembic `042`, FR-7.11) and merges nothing; it counts towards a merge only in the final check, with plans whose rooms agree. Photo matching stores one after tier 1, for each candidate tier 1 does not match whose photos tier 1 did not pair reach `embedding.min_similarity` on their second pair, and only where the location rule proposes the pair (same street, bedrooms and type, pins within about 35 m and a similar size, or one house number and postcode; not one agent's two live listings, nor different house numbers), never in the wider band tier 1 reaches. A POSSIBLE by LOCATION becomes one by PHOTO_EMBEDDING, and keeps that basis when the location rule finds the pair again; any other basis stays, with the score added. `updated_at` does not move, so a pair already pushed as POSSIBLE is not pushed again. The score shows in `manage_dwellings.py show` and `possible` and in the match push, and `match` lists tier 2's matches with the photos tier 1 paired and the score, and counts them by band. Since the embedding task runs photo matching again, a relisted house is stored for review once its photos have their vectors.

**Matching by floorplans.** Agents retake, edit and stage a house's photos, but they reuse the drawing of its plan. After the floorplan task stores a plan, `db/floorplan_matching.py` compares the listing's plans with those of its candidates: the location rule's (same type, pins within about 35 m) and photo matching's (the same street, up to 200 m), with bedrooms at most one apart and a pair whose counts differ held for review, and only when both listings have a plan with a wall map. The pair's score is the best overlay of any plan of one with any plan of the other. At or above `floorplan.min_overlay` (0.5 by default; no pair of different houses measured in November 2026 overlaid above 0.38, and plans of one house shared the drawing at 1.00) it is stored as POSSIBLE by FLOORPLAN, with its score in `listing_matches.floorplan_score` and the matching photo pairs tier 1 finds, however few (Alembic `036`). A floorplan match merges only through the final check below; a plan alone must wait until identical neighbouring houses drawn by one firm have been measured. A POSSIBLE by LOCATION becomes one by FLOORPLAN; a pair already stored on another basis keeps it and gains the score. The score shows in `manage_dwellings.py show` and `possible` and in the match push. `manage_photos.py floorplan-match` runs it over plans stored before it existed, and `floorplan-report` shows how well the plans of labelled pairs overlay, to set the threshold: pairs in one house, pairs set apart by hand, candidates whose house numbers differ, and those not labelled. It names the houses with a coloured and a black-and-white plan, and the different houses that overlay closely, with their agents.

Relist, duplicate listing and possible match are derived from the dwelling and shown as badges on the email card of a new listing. RELISTED and DUPLICATE LISTING take the place of NEW, and the summary counts those cards as relisted or duplicate listing; POSSIBLE MATCH sits beside NEW. RELISTED names the earlier listing's off-market date and last price: "RELISTED (off 14/10/2026, was £410,000)". A house that comes back after a completed sale (Sold STC, Under Offer or Reserved, then off the market at least 45 days later) is not called a relist. A match that involves a watched house, possible or confirmed, is pushed once, with the confirm and reject commands in the message.

**Verdicts.** A verdict belongs to the house, not to one listing (`dwelling_verdicts`, Alembic `023`), and every listing of the house shows it through `v_listing_verdicts`, including a relist once it is matched to the house. The only verdict is REJECT: the daily email leaves the house's listings out, and a new listing that is only a possible match to a rejected house is still shown, with a note naming the rejected listing. A merge keeps the surviving house's verdict, or takes the other's when it has none; a rejected match leaves the verdict with the listing it was given on.

**Viewings and findings.** A viewing belongs to the house too (`viewings`, `viewing_photos`, `findings` and `finding_photos`, Alembic `046`, `db/repositories/viewings.py`): the listing it was booked through, the date, who went, a first impression (go_on, maybe or no) and notes; the photos taken on it, uploaded through the API or from a folder by `utils/viewing_photos.py` to the private bucket `viewing-photos` under `viewings/<dwelling_id>/<viewing_id>/<file name>` with the time each was taken from its EXIF data (a time without an offset is UK time; HEIC times need `pillow-heif`), a file name the viewing holds already skipped, and private: never in an email, a push, an issue or a link; and the findings on the house, each with its room or the place outside (front, rear, side, garden or roof), category (damp, cracks, roof, heating, electrics, plumbing, windows, asbestos, garden_fences, trees, layout or other), severity (cosmetic, moderate, serious or deal_breaker), fix, cost as a low and a high figure, the specialist who must look first, whether it is optional, its status (open, confirmed, dismissed or fixed) and the photos that show it. Every listing of the house shows them. A merge moves the other house's viewings and findings to the one that stays; a rejected match sends a viewing, with its findings, back with the listing it was booked through.

**Valuation.** `estimate_price` in `db/estimate_price.sql` values a house by the prices per m² of similar-size houses near it: what they sold for where enough sold, else their asking prices. A house's area is the one its plans give it, as the location rule settles it (`v_plan_sizes`, Alembic `047`; the living area by default, the total with `p_living => false`), else the agent's size, else the usual area of houses like it (`typical_area`, FR-12.10): the median floor area of the latest certificate of each house of its type and, where known, of its bedrooms and one or two more habitable rooms, from the first of these with at least three: on its own street in its postcode, in its postcode, in its postcode with a semi-detached and a terraced house taking both (a listing and a certificate often disagree on an end house), on its street in the other postcodes of its sector (GU24 0 for GU24 0EH, Alembic `060`), and so with both (`certificate_area`, Alembic `059`; `area_from` `certificates`, `typical_from` the scope: `street`, `postcode`, `postcode, S and T`, `street nearby`, `street nearby, S and T`), as an estate is built to a few sizes, often unlike the streets around it; else the median plan area of listings of its type and bedrooms within 1 km, else 2 or 3 km, from at least five (`area_from` `typical`, `typical_from` `listings`); their quartiles the range. `p_certificate_area => false` takes the listings' only, `p_typical_area => false` leaves such a house unvalued; `area_from` says which. `typical_m2` gives the usual area for every house, and a listed area over 1.2× it is valued at that cap (`capped`; `p_area_cap` another multiple, NULL none). A house whose own certificate is known is valued at its floor area instead, the sales' own measure, before its plan's or the agent's (FR-12.17, Alembic `064`, `dwellings.epc_certificate_id`; `area_from` `own certificate`, no factor or cap applied; `certificate_m2` gives it, lodged by the day valued, whatever area is valued; `p_own_certificate => false` values from the plans): one house's plan gave 98.7 m² where its certificate gives 90 m², and in December 2026 the backtest found estimates 6.3% from the prices at each house's own certificate area, against 10.1% as it was. `manage_sold_prices.py areas` matches each house of a listing with a house number (or a UPRN) and a full postcode to its address's latest certificate with a floor area, its postcode searched when not in the last 90 days and the certificate read in full once; `manage_sold_prices.py certificate 123456789 1111-2222-3333-4444-5555` sets one by hand (its house's postcode searched when the certificate is not stored), which a match leaves alone, `none` says it has none, `auto` leaves it to the next match, and the listing alone prints it; a merge keeps the one set by hand, else the older house's. `offer_price` takes `p_area_m2` to value at an area given, and `backtest --no-own-certificate` measures the plans' areas against it. A sale's type is what its conveyancer registered, and some are wrong: a house in the middle of a terrace of four was registered semi-detached, and so valued semi-detached houses near it. `manage_sold_prices.py check-types` checks the sales that value a house against the form their certificates give (FR-12.18, Alembic `065`, `sold_prices.epc_certificate_id`): it reads the certificates not read for their form yet, at most 300 a run (`--limit`), and counts the disagreements, listing the mid-terraces registered detached or semi-detached; with a listing ID, only the sales that house is valued from. `sold_comps` gives each sale's `certificate_form`, and `show` marks one that disagrees. Nothing else changes unless asked: `p_certificate_type => true` (`show` and `backtest --certificate-type`) counts a sale its certificate calls mid-terrace as terraced. A semi-detached house and an end of terrace are often one house by two names, so that disagreement is only reported. A plan that names a garage without its size leaves the garage in the living area: in December 2026, 72 of 1,522 homes for sale, valued about 11% too high by the five that sold. `estimate_price` takes a typical garage off such a plan (FR-12.19, `garage_to_take_off`; `area_from` `plan less garage`, `garage_m2` what was taken off): the median of the garages the stored plans do give a size for (`typical_garage_m2`, 12.5 m² with fewer than 20), also where only the room graph saw the garage; not where the total leaves it out, the garage was converted, or it would be over a quarter of the area. `show` calls the area approximate; `p_typical_garage => false`, and `backtest --no-typical-garage`, leave it in. A building apart from the house that the plan counts, such as a garden office, comes off too (FR-12.21, `outbuilding_m2`; `area_from` `plan less outbuilding`, or `plan less garage` when a garage does as well): the rooms the room graph puts on a floor of their own ("outbuilding", "Building 2") or named as one ("Garden Office"), at the size the room graph's model reads on the plan (`room_graph`'s `apart`; `floorplan-graphs` reads again the plans with such a building that were read before it did), else the size OCR read, 6 m² or more and at most 40% of the living area, unless the plan's total leaves them out: it says so ("Excluding Outbuilding", the room graph's `apart_counted`), the settled size is a plan of the house alone, or, where the plan does not say, the house without them would be smaller than its own rooms or further from its certificate's area. The living area stored with the plan is unchanged, as listings are matched by it. The sales near a house are of its type and size, of any age: in December 2026 a house of 2010 was valued at £288,000 from 132 sales, nearly all Victorian terraces, where the houses of its own development pointed to £325,000 to £345,000. A certificate says when its house was built, by a year or an age band (FR-12.20, Alembic `066`, `epc_certificates.built_year`: the band's middle, 1890 for "before 1900"); one read since keeps it, a bulk file gives it, and `manage_sold_prices.py ages` asks the ones read before, at most 2,000 a run (`--limit`), or with a listing ID only those it needs. `house_built` gives a house's own year from its certificate, else its description ("built in 2010", "a 1930s semi-detached", "Victorian terrace"; not an extension's, nor "Victorian style"), else its postcode's certificates where two thirds of at least three agree within 20 years. `show` prints it, how many of the sales are of houses built within 20 years of it and what those fetched per m². `p_age_scale => 25` (`show` and `backtest --age`, `--age 15` another scale) multiplies each sale's weight by exp(-years apart / 25), one of unknown age counting as 50 years apart; the search itself stays, and a house whose own age is not known is valued as before. `--built 2010` gives it by hand for one `show`, and `backtest --age --own-age` takes it from each sold house's own certificate, what a known age is worth. It is off by default until the backtest shows it helps; the backtest also reports the error by when the houses were built. It looks within 1 km and 15% of the area first, and with fewer than three comparables widens to 2 km and 25%, then 3 km and 25%, naming the search it used in `radius_km` and `size_tol`; a radius or tolerance passed searches that once. `neighbour_comps` lists the comparables for sale. Where sold prices are loaded, it values from sales first (FR-12.4, FR-12.5): `sold_comps` lists the category A sales of the house's type from the last 24 months whose certificate's floor area is within the tolerance of the house's area, searched and widened the same way, and with at least `p_min_comps` of them `basis` is `sold`; otherwise it values from asking prices as before, `basis` `asking`. `sold_comps` and `asking_comps` say how many of each it found; asking prices are searched only when too few sales are found (`asking_comps` NULL otherwise), which keeps a valuation from sales from scanning every listing three times. A certificate leaves a garage out, so the living area is the like-for-like one. A listing's type is put in the Land Registry's terms by `land_registry_type` (an end of terrace, a mews or a town house is terraced). Where it names none ("House", "Bungalow", "Cottage" or no type at all, about 3% of listings), `listing_sale_type` takes the type of another listing of the house, else the first place the house's descriptions call it detached, semi-detached or terraced (`type_from_description`: "a three bedroom semi-detached family home", while a detached garage or a roof terrace is not the house); `sale_type_from` says which. A flat listed as a house ("a spacious top-floor apartment", typed semi-detached) is valued as a flat (FR-12.22, `described_as_flat`; `sale_type_from` `described as a flat`), and `offer_price` gives `sale_type` so that a query can leave flats out; a house converted into flats is not one. For a house none of these settle, `manage_sold_prices.py type 123456789 T` sets its type by hand on the house (`dwellings.sale_type`, Alembic `053`; `O`, other, for a house not to value from house sales, such as a park home or a former pub; `none` clears it), and `--file` reads a list noted from the photos, a listing ID or Rightmove URL, a comma and the type on each line ("T (End of Terrace)", "Link Detached"), a type that is none of D, S, T and F ("removed by agent", "Bungalow") being other; set by hand, it comes before the listing's own type, and a merge keeps it. A type passed to a call wins over all: `estimate_price('123456789', p_type => 'D')`. `offer_price` takes `p_sold_discount` off only an estimate made from asking prices. `manage_sold_prices.py backtest` measures how far the valuation is from real outcomes (Alembic `054`, `valuation_backtest`): each house whose listing went sale agreed is linked to its own Land Registry sale (same street and type, within 0.6 km of its pin, completed 2 weeks to 9 months later at 85% to 105% of its asking price, and the only sale that fits), valued as at the day its sale was agreed from earlier sales only (`p_as_of`), and compared with the price it sold for: the median error, the bias, the share within 10% and 20%, beside the asking prices' own error, and each sold house's EPC area over the floorplan area valued. `--area-factor 0.95` runs a variant valuing the house's area as a certificate would measure it (`p_area_factor`), `--own-epc` one valuing it at its own certificate's area (`p_area_m2`: what a true area is worth, though a live listing names no house to find its certificate by), `--no-typical-area` one leaving a house whose listings give no area unvalued, as before the usual area valued it, `--no-certificate-area` one taking the usual area from listings near it only, `--no-area-cap` one valuing listed areas far above the usual one as listed (`--area-cap` another multiple), and `--trend` one carrying the index on to the day valued (`p_trend`). The index is read as published on the day valued, its months to 2 months before. Each variant is reported by where its areas came from, each source with how far its areas were from the sold houses' own certificates', by the quarter the sales were agreed (a bias growing with time is a market moving faster than the index shows), against the model as it is on the houses both valued, and for listed areas over 1.2× the usual one (Alembic `055`). In December 2026, on 231 houses: the model as it was valued 103 from sold prices, a median 10.1% from the price (bias +9.2%); at each house's own certificate area 6.3% (+4.4%) on the same houses; the usual area valued 113 more at 6.8% (+5.6%), so it is the default; and the 14 houses listed at over 1.2× the usual area were 20.1% too high, 13.0% capped at it, with no other house changed, so the cap is the default. Sized by the certificates around them instead (`certificate_area`), 126 of the 127 houses without an area were 3.8% from their own certificates' areas, against 10.4% by the listings' usual area, and their error fell from 7.6% to 7.0%; over all houses from 8.7% to 8.0% (6.2% calibrated), 90% within 20%. The backtest values without calibration and reports it (FR-12.12): the median of what the houses sold for over their estimates, the error with it, and the factor fitted on the earlier half of the houses by the day their sales were agreed, applied to the later half; `--calibrate` stores it as the setting `valuation.calibration` (`manage_sold_prices.py backtest --calibrate`, 0.5 to 1.5), and `estimate_price` multiplies every estimate from sales and its range by it from then on (`calibration` says the factor; `p_calibration` passes another, 1 none). In December 2026 the estimates were a steady 7% above the prices quarter after quarter (2026 Q1 +7.0%, Q2 +6.5%), so a factor holds; `--trend` raised the bias (+7.7%), the index still rising in the months before those sales, and stays off. `--calibrate` stores the factor only when at least 30 houses were valued from sales and the factor fitted on the earlier half did not make the later half's error worse; otherwise the stored one stays. `--estate` runs a variant moving each estimate toward the level of the sales next to the house (FR-12.13, `p_estate`): the comparables on its street or in its postcode, or within 0.3 km (`--estate-km`, `p_estate_km`), whose weighted median £/m² over all the comparables', raised to n / (n + 3) for n of them (`--estate-k`, `p_estate_k`), multiplies the estimate and its range (`local_comps`, `estate_factor`): one sale next door moves it a quarter of the way, three half, so a house on an estate that sells below the streets around it is valued nearer its neighbours' prices; in December 2026 it changed the error by a few tenths either way and left the worst houses where they were, so it stays off. `--street-cap 1.1` runs one capping each estimate from sales, as calibrated, at that multiple of the highest price a house on its own street fetched (FR-12.16, `p_street_cap`, Alembic `063`), where at least 3 sold there: the comparables are houses of its type and size within 1 km, so a house on a street that sells below the streets around it, or one whose certificate area takes in an attic room on a street of small terraces, can be valued above anything its street has fetched. `estimate_price` always gives what its street sold for, `street_sales`, `street_median` and `street_high` (any house but a flat, of any size, category A, in the 5 years before the day valued, within 1 km of its pin, at today's prices), and `street_factor` what the cap multiplied the estimate, its range and the expected price by (1 without it); the backtest reports the houses valued above their street's highest sale, those within it and those with fewer than 3 sold there, and `show` prints the street's sales and how far the estimate is above the highest. `show --area 90` values the house at an area given, its own certificate's say. The backtest also gives the houses by how far the calibrated estimate was above their asking price, with how they sold against it (FR-12.14): a model far above the asking price has usually missed what the agent priced in (condition, a busy road, the construction, a wrong area) rather than found a bargain. And it fits the expected sale price, the asking price moved toward the estimate, `asking × shift × (estimate / asking)^weight`, by least squares on the logs of what the houses sold for, beside the asking price alone and fitted on the earlier half applied to the later half; `--calibrate` stores the weight and shift as `valuation.sale_weight` and `valuation.sale_shift` when that beat the asking price alone on the later half, and `estimate_price` gives `expected_price` from them (none stored: the asking price itself; `show` prints it). The sales a house is valued from are of houses in every state, so a house that needs work sells below its estimate by about the works, and a "2+1" (the third bedroom a box room) £20,000 to £30,000 below an ordinary three-bedroom house (FR-12.15). `house_condition` finds both in the latest description of each of the house's listings: a dictionary of phrases (`house_condition_phrases`, Alembic `056`, in lower case: "requires refurbishment", "in need of modernisation", "lick of paint", "box room", "2+1"; phrases of need only, as "full refurbishment" is as often "has undergone a full refurbishment") and what each level costs (`house_condition_levels`: touch_up £40, modernise £200 and refurbish £400 a m² of the area valued, the highest found counting, raised by `valuation.works_inflation`, 5% a year, from the day they were priced, `priced_on`, to the day valued; two_plus_one £25,000 off; and, Alembic `057`, non_standard construction, "concrete construction", "no-fines", "PRC", "steel framed", 15% of the estimate off; and, Alembic `058`, the use converted, a house let as flats or an HMO, "converted into two", "self-contained apartments", "HMO", 20% off). A phrase may be a regular expression (`pattern`), for words between: "in need of (?:general |some )*modernisation"; the text it matched is the phrase reported, and one that does not compile is refused when stored. `estimate_price` gives `condition`, `works` (`works_from` dictionary, or passed: `p_works` the whole amount or `p_works_per_m2` a rate, for any house), `layout`, `layout_discount`, `construction`, `construction_discount`, `house_use`, `use_discount` and `value_as_is` (the estimate less all four); `offer_price` takes the works off when no viewing has found any (`refurb_from` `description`; `p_refurb_per_m2 => 400` prices them at a rate, `per_m2`) and the layout's and construction's amounts off the value made from the estimate. The backtest reports each level against the houses that named none: how far below the estimate they sold, per m² for a condition, in pounds for a layout and as a share for a construction, beside the dictionary's figures, so the figures can be set from what houses sold for. Both tables are the dictionary, to edit by hand: `INSERT INTO house_condition_phrases VALUES ('needs a new kitchen', 'modernise')`, `UPDATE house_condition_levels SET cost_per_m2 = 450 WHERE level = 'refurbish'`. Alembic `062` adds agents' ways of saying the third bedroom is reached through another ("bedroom three, which is accessed via bedroom two", "access to the third bedroom is through the master bedroom", "bedroom 3 off bedroom 2"), each with a bedroom on both sides, as an en-suite reached from a bedroom is no 2+1. What a viewing or the photos show that the text and plans do not, `manage_sold_prices.py condition 123456789 refurbish --note "seen on the viewing"` sets by hand on the listing's house (`house_condition_set`, Alembic `062`): it overrides what the descriptions and plans say for the level's aspect (its phrase "set by hand" and the note), `none --aspect layout` says the house has none of that aspect (a plan's 2+1 read wrong), `auto --aspect layout` leaves it to the descriptions and plans again, and the listing alone prints each aspect and where it came from. Set on the house, a relisting keeps it, and a merge moves it to the house kept unless that has its own. Each sale's price is brought to today by the UK House Price Index (FR-12.6): times its local authority's index for its type in the latest month published, over the index of the month it sold in (`price_today`, `hpi_change`), the area's index of all properties where its type has none; a sale after the latest month, or in an area without an index, keeps its price. The index lags the market, by its publication and by the months between a sale agreed and completed, so `p_trend => true` carries it on past its latest month to the day valued (from the sale, for a sale after that month) at the pace the area's index moved over its last 6 months, for at most 6 months (`trend_change`); in a falling market, sales brought only to the latest month stay too high. `price_per_m2` and the estimate use today's prices. Nearer sales weigh more (FR-12.7): `sold_comps` lists the sales on the house's own street (`same_as` `street`, streets compared by `street_key`, so Tyle Rd is Tyle Road) or in its postcode (`postcode`, when its dwelling has a full one) first, then the rest nearest first, each with a `weight` of 1 / (1 + km), doubled on its street or postcode; the estimate and its range are the sales' weighted quartiles of £/m². Run the file again after a change, as postgres: it also sets `apply_place_transition`'s row estimate to one, as the default of 1,000 made every query through `properties_summary` look a million times larger than it is, and so compiled by JIT for seconds.

**Sold prices.** `manage_sold_prices.py` loads HM Land Registry's Price Paid Data into `sold_prices` (Alembic `048`, FR-12.1): the yearly files from 2022 (`pp-2025.csv`, about 130 MB, read as it downloads) and each month's update file, keeping the sales in the postcode districts of the postcodes the listings were placed in, or those named with `--district`. A sale is stored by the Land Registry's transaction ID, so a file loaded twice changes nothing; the monthly file adds, changes and deletes sales by it. Category B sales (repossessions, buy-to-lets, transfers to companies) are stored, marked, and only category A sales value a house. Each sale takes its postcode's coordinates from postcodes.io's bulk lookup (FR-12.3); a postcode Royal Mail has since retired, which that lookup drops, takes its last coordinates from postcodes.io's retired-postcode lookup and marks the sale `postcode_retired` (Alembic `049`), and a sale whose postcode changes is placed again. The same lookup gives each sale its local authority's ONS code (`area_code`, Alembic `051`); a retired postcode takes the one most sales of its postcode sector lie in. `manage_sold_prices.py hpi` loads the UK House Price Index for those local authorities into `house_price_index`, by month and property type from 2020: the latest monthly full file (`UK-HPI-full-file-YYYY-MM.csv`, out about seven weeks after its month), or `--month`'s, or `--file`; a revised figure replaces the one stored. Sales without a postcode (land and new plots) are skipped. Sales reach the files two weeks to two months after they complete. Wherever these prices are shown: "Contains HM Land Registry data © Crown copyright and database right 2021. This data is licensed under the Open Government Licence v3.0."

**Sold prices update.** `workers/sold_prices_update.py` runs weekly (schedule row `sold_prices_update_weekly`, Alembic `052`, first at 05:30 the morning after the deploy, FR-12.8): `update` (the current month's Price Paid file, then the new sales' coordinates and local authorities), `areas` (the new sales' EPC floor areas: a postcode is searched again when a sale was loaded or changed since its last search, so a certificate lodged for the sale is found) `hpi` (the latest index file) and `calibrate` (the backtest of the model as it is with the new sales, storing its calibration when it holds, so the factor follows the market; a minute or two). Both files come out monthly, so each is applied within a week, and applying one again changes nothing. Grafana shows one `Sold prices update` line for each line a step prints, with the step; a step that fails is logged and the others run, and `areas` is skipped with a warning without `EPC_API_TOKEN`. The task's payload can name the steps: `{"steps": ["hpi"]}`.

**Floor areas.** A sale carries no size, so `manage_sold_prices.py areas` gives each house sale (detached, semi or terrace, category A, the last 24 months or since `--since`) the total floor area of its Energy Performance Certificate (FR-12.2, Alembic `050`). It searches the EPC register's API (`https://api.get-energy-performance-data.communities.gov.uk`, the bearer token in `EPC_API_TOKEN`) once per postcode for its certificates, kept in `epc_certificates`, with each postcode searched in `epc_postcodes`. A search gives no area, so a sale's certificates are read in full, best first, until one gives it: the one lodged last before the sale (or up to 30 days after), else the first after. A certificate is a sale's when its address holds the sale's PAON as a whole phrase, the words of its SAON and, for a numbered house, the first word of its street, so 1 Itest Road is not 11 or Flat 1. Certificates are typed by hand, so a name may be misspelt (Dahila for Dahlia, Annex for Annexe) and a street written as one word or two (Edenway); numbers must match exactly, and a named house needs no street, which some certificates leave out. Each certificate is read once; `--limit` caps the postcodes searched in a run, and 20 failed requests in a row stop it. `--file` loads the register's bulk download (a zip or its `certificates.csv`) instead of the API. Flats and the Land Registry's "other" type are left out, and a sale no certificate names keeps none. Then it searches the postcodes of houses for sale whose listings give no area (no plan, no agent's size), those still on the market first, each again after 90 days, and reads the latest certificate of each house there (a flat's address is skipped), up to 40 a postcode, for its floor area, built form, property type and habitable rooms (`epc_certificates.kind`, D, S, T or F, Alembic `059`), which size such a house (`certificate_area`); where its own postcode then holds fewer than three like it, the other postcodes of its sector its street's sales are in are read too; `--no-listings` skips them, and the weekly update runs both.

**Refurbishment estimate.** A house's estimate is the sum of the low and the sum of the high costs of its open and confirmed findings, optional ones left out; it is provisional while a counted finding is serious or a deal-breaker, waits for a specialist, or has no cost (FR-11.4, FR-11.5). `manage_viewings.py show` prints it with what makes it provisional, and `offer_price` in `db/estimate_price.sql` (run the file again to update the functions) takes it when no `p_refurb_cost` is passed: the middle of the range, or its high end with `p_refurb_high => true`, saying so in `refurb_from` and `refurb_provisional`. A cost passed by hand still wins: `SELECT * FROM offer_price('123456789')`, `SELECT * FROM refurb_estimate('123456789')`.

`manage_viewings.py` records a viewing (`add`, which uses again a viewing of the house on the same date, so the same command run twice stores nothing new), uploads a folder of photos to it, shows the house's viewings and findings, and records, changes and dismisses findings. A finding names the photos that show it by file name or id. On the server the photos come from `/opt/movepaser/viewings_inbox`, mounted read-only in the worker as `/app/viewings_inbox`; from a phone or a PC the API takes them directly.

**Importing findings.** An assessment written elsewhere, from the photos, comes in with `manage_viewings.py import <listing_id> FILE.json`: a list of findings, or an object naming the viewing they come from.

```json
{
  "viewing": 12,
  "findings": [
    {"category": "damp", "severity": "moderate", "description": "Mould on the shower-room ceiling",
     "room": "bathroom", "fix": "Extractor fan, stain block and repaint", "cost": [300, 800],
     "photos": ["20261205_144543.jpg"]},
    {"category": "garden and fences", "severity": "moderate", "description": "Fences down", "cost": 2000},
    {"category": "trees", "severity": "serious", "description": "Large tree close to the house",
     "specialist": "structural engineer", "status": "open", "optional": false}
  ]
}
```

`category`, `severity` and `description` are required; `room`, `fix`, `cost` (a number, `[low, high]` or `{"low": .., "high": ..}`), `specialist`, `optional`, `status`, `photos` (file names or ids of the house's viewing photos) and `viewing` are not. Words are read loosely ("Garden and fences", "deal-breaker"). The file goes in whole or not at all: every problem is listed by the finding's number and nothing is stored. A finding whose category and description the house holds already is skipped, so a file imported again adds nothing, and `--dry-run` checks the file and its photos without storing.

The analytics views `latest_properties_with_full_location` and `properties_summary_market` return one row per house, from its representative listing in `v_dwelling_latest`: a house advertised by two agents, or relisted, counts once, and is off the market only when all its listings are. They end with `dwelling_id`, `live_listings`, `first_added_on` (the earliest `added_on` across the house's listings) and `verdict`. The two view files live outside Alembic, so after a change they are re-applied by hand, each in one transaction: `psql -1 -v ON_ERROR_STOP=1 -f db/create_properties_view.sql`, then the same for `db/create_context_views.sql`.

`v_listing_history` (Alembic `026`) is every snapshot with `valid_during`, the period it was current: from its `created_at` up to the listing's next snapshot, open for the latest. The listings as they stood at a moment are one filter, `SELECT * FROM v_listing_history WHERE valid_during @> timestamptz '2026-10-01 12:00 Europe/London'`. The period starts when the scraper saw the change, not when it happened on Rightmove.

### 3. Immutable snapshot history

The `listing_snapshots` table never UPDATEs listing data — every meaningful change is a new row. `has_changes(listing_id, new_data)` in `db/database.py` compares against the latest row on the tracked fields:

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

`scraper/services/scraper_service.py`. Both the per-property watchdog timeout and the Playwright crash-phrase path (`Target crashed`, `Page crashed`, `Target closed`, `Browser closed`) write a `listing_scrapes` row in addition to flipping `listing_state.scrape_status`. Previously only the success path persisted; *"what failed today?"* SQL returned 0 rows even on days with crashes and timeouts, making post-mortem impossible. With parity, the audit feed groups cleanly by message — `Scrape timeout (>120s) - watchdog` vs `Target crashed` — and the difference between page-side fragility and our timeout policy is visible at a glance.

### 10. Crash-phrase short-circuit in `extract_property_details`

Every `await page.query_selector` / `await page.evaluate` inside the parser sat under its own `except Exception` that swallowed and continued. When Playwright's `Target crashed`, that meant ~20 lines of identical error logs per property as each selector attempt failed against a dead tab. Helpers (`get_text`, `get_status`, `get_description`, `get_added_on`, `get_reduced_on`, `get_size`, `get_tenure`, `get_council_tax_band`) now check `_is_crash(e)` and re-raise so the outer service handler restarts the browser immediately — one propagated `Target crashed` line per failure instead of twenty.

### 11. Freshness audit + removed-snapshot inheritance + OFF THE MARKET consolidation

The two-phase pipeline only re-scrapes a property when Phase 1 sees its search-result card with a changed hash. Once a listing falls off the searchable pages (removed, sold-and-delisted, search sort pushes it out), it's frozen at its last snapshot indefinitely — a SQL audit found 666 stale-but-marked-active properties.

`workers/freshness_audit.py` runs daily at 08:00, walks the 1,500 oldest `completed` properties (excluding already-OFF-THE-MARKET — terminal state, never legitimately reverts), fetches each over plain HTTP with a browser UA, and re-queues for Phase 2 anything showing a removal banner (BEM `propertyUnpublished*` selector OR strong phrase) or price/status drift vs the latest stored snapshot. No Playwright: with 5 requests in flight the batch takes about five minutes. In November 2026 the pool held about 1,250 listings, so every one is checked daily (Alembic `028`; at the earlier 250 a day a removed listing could show as available for over a week). Price, sale status and agent come from the packed `window.__PAGE_MODEL` data in the raw page (`prices.primaryPrice`; status from the `SOLD_STC` / `UNDER_OFFER` / `RESERVED` tags that match a name in `statuses`, no matching tag = available; `customer.branchId`). Pages that load but give neither price nor status are counted as `unreadable` in the run summary, and a warning is logged when most pages are unreadable, which means the page format changed. A check that fails outright (timeout, connection error, HTTP 5xx) is logged as a warning with the listing ID and the reason, and the listing is tried again on the next run. The agent read from a live page is stored for listings that lack it, so older listings get their agent without a re-scrape; the run summary counts these as `agents_recorded`. The size read from the page's `sizings`, in square feet and checked against the bedrooms, goes into the latest snapshot when it differs, counted as `sizes_corrected`; a page with an empty list ("Ask agent") clears it. Floorplans on the page that are not stored yet get a floorplan task, counted as `floorplans_queued`.

When the scraper writes a removed snapshot it now *inherits* display fields (price, bedrooms, address, description, coordinates) from the previous good snapshot via `get_latest_snapshot()` and `data['address_id'] = latest['address_id']` — without inheritance the email card rendered "Price not available / Location not available / Unknown type". `insert_property()` short-circuits the address-resolution ladder when a pre-resolved `address_id` is passed.

Status taxonomy: the previously separate `'removed'` (agent withdrawal) and `'OFF THE MARKET'` (legacy detector) rows were collapsed into a single `OFF THE MARKET` umbrella in Alembic `007`. Email suppression rule means SOLD STC → OFF THE MARKET transitions don't trigger a follow-up email (the SOLD STC notification already conveyed the actionable signal); available → OFF THE MARKET still notifies because that's an agent withdrawing without a sale.

### 12. Alembic as the single schema source of truth

The schema used to live in two places: a 395-line `init_schema()` Python method (CREATE statements run on every worker startup) AND 24 standalone `db/migrate_*.sql` files (run separately by `init_test_db.py` and historically by hand on prod). Every table drop required cleaning *three* places (Alembic migration + `init_schema` Python + the standalone SQL file); the recurring CI failures (a `CREATE INDEX` left behind on a dropped table) traced directly to that triple bookkeeping.

Consolidated in `alembic/versions/012_consolidated_baseline.py` — one idempotent migration (`CREATE TABLE IF NOT EXISTS` / `CREATE OR REPLACE` / `ON CONFLICT DO NOTHING`) that captures the entire post-011 schema: 16 tables, ~40 indexes, 6 trigger functions, 4 seed `scheduled_tasks` rows. Each schema block is split into individual statements by a small `_split_statements()` helper that respects `$$ ... $$` function bodies (asyncpg's prepared-statement protocol rejects multi-statement strings). Production deploys run `alembic upgrade head` → 012 is a no-op (everything exists). Fresh DBs run `alembic stamp 011 && alembic upgrade head` → 012 creates everything. `db/database.py::init_schema()` was deleted; the worker startup no longer calls schema setup at all.

---

## Quality & CI/CD

- **1,993 unit tests** in `tests/unit/`, pytest + pytest-asyncio, deterministic mocks.
- **412 integration tests** spin up Postgres in-job and exercise the real DB layer, the SQL valuation functions included.
- **Coverage**: both suites together cover 93% of `scraper`, `workers`, `db`, `utils` and `api` (the packages `pytest.ini` measures; the CI database bootstrap and the logging and MinIO set-up are left out). Neither alone shows it, since the unit tests mock the database and the integration tests leave most parsing to the unit tests, so CI's `Coverage` job combines the two jobs' data and puts one table in the run summary. The scraper's extractors are tested in a real browser against saved Rightmove pages (`tests/fixtures/rightmove/`, `CHROMIUM_EXECUTABLE` for a browser other than Playwright's), and geocoding against a stand-in for postcodes.io served on localhost.
- **E2E** runs Playwright against a sandbox URL — nightly, not per-PR.
- **CI** (`.github/workflows/ci.yml`): every PR runs `Linting` (ruff), `Unit Tests`, `Integration Tests`. The lint config in `pyproject.toml` enforces critical pyflakes/syntax rules plus `T20` (no stray `print()`) — files still being migrated from `print()` to `logger` are grandfathered via `per-file-ignores`, which doubles as the migration backlog. Concurrency cancels superseded runs; `paths-ignore` skips docs/markdown changes.
- **Deploy** (`.github/workflows/deploy-production.yml`): triggers on `push: main`, runs its **own** unit-test job as a gate, then SSHes to the IONOS VPS, backs up the database (`backup_database.sh`: a compressed `pg_dump` in `backups/`, the newest 10 kept; a failed backup stops the deploy), transfers the tree with rsync, runs Alembic migrations inside a container, rebuilds images, rolls the stack, and after a successful deploy prunes Docker's build cache to the most recently used 10 GB (each build leaves about 1 GB of layers; a failed prune never fails the deploy). Decoupled from CI — no fragile `workflow_run` chain. MinIO's API and console are published on loopback only, so the bucket, which allows downloads without a login, is never on a public address; the console is reached through an SSH tunnel (`ssh -L 9001:127.0.0.1:9001 root@<vps>`).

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
pytest tests/unit/ -q                       # 1,993 unit tests, ~20s
pytest tests/integration/ -q                # 412 integration tests; requires Postgres
```

Common operational commands:

```bash
python trigger_scraper.py                   # run scraper now
python trigger_geocoding.py                 # backfill geocodes
python trigger_email_notification.py --minutes 1440
python manage_scheduler.py list             # show cron-style schedules
python manage_watchlist.py add 123456789 --reason "auction soon"  # watch the house a listing belongs to
python manage_watchlist.py hot 123456789 2026-12-03               # check it hourly until then
python manage_watchlist.py list            # watched houses with their listings, agents, prices, statuses
python manage_watchlist.py rm 123456789    # stop watching (the entry is kept)
python manage_dwellings.py show 123456789   # the house of a listing: its listings, matches, number, notes
python manage_dwellings.py possible         # possible matches waiting for a decision
python manage_dwellings.py confirm 123456789 987654321   # same house: merge
python manage_dwellings.py reject 123456789 987654321    # different houses: never match again
python manage_dwellings.py neighbours 123456789 987654321   # different houses next to each other: also a comparable
python manage_dwellings.py set 123456789 --number 14 --source VIEWING   # also --flat, --postcode, --notes
python manage_dwellings.py verdict 123456789 REJECT --reason "next to the railway"   # leave the house out of the email
python manage_dwellings.py verdict 123456789 --clear                     # or no option: show the verdict
python manage_viewings.py add 123456789 --date 2026-12-13 --impression maybe --photos /app/viewings_inbox/house  # a viewing with its photos
python manage_viewings.py show 123456789     # the house's viewings and findings
python manage_viewings.py finding 123456789 --category damp --severity moderate --description "Mould on the ceiling" \
       --room bathroom --cost 300-800 --photo 20261205_144543.jpg    # also --fix, --specialist, --optional, --viewing
python manage_viewings.py change 12 --status confirmed --cost 1k-2k    # or dismiss 12
python manage_viewings.py import 123456789 assessment.json [--dry-run]   # findings from a file, all or none
python manage_sold_prices.py load               # the Land Registry's yearly files from 2022, for the listings' districts
python manage_sold_prices.py update             # the current month's file: additions, changes and deletions (weekly task)
python manage_sold_prices.py areas --limit 50   # floor areas from EPC certificates, 50 postcodes a run (EPC_API_TOKEN)
python manage_sold_prices.py hpi                # the UK House Price Index for the sales' local authorities (weekly task)
python manage_sold_prices.py show 123456789     # a house's estimate and sold comparables (load db/estimate_price.sql first)
python manage_sold_prices.py type 123456789 T   # a house's type by hand, where nothing says it; --file for a list
python manage_sold_prices.py condition 123456789 two_plus_one  # a condition or layout by hand; none/auto --aspect
python manage_sold_prices.py backtest           # the valuation's error against what houses really sold for
python manage_sold_prices.py summary            # the sales stored, by postcode district, and how many have a floor area
python manage_photos.py backfill                 # hash every photo in MinIO not hashed yet (resumable)
python manage_photos.py whitest --top 30 --save /tmp/whitest   # the whitest images, to set the white-canvas share
python manage_photos.py compare 123456789 987654321   # two listings' photos side by side, with the share
python manage_photos.py report                   # share of matched pairs that photos confirm
python manage_photos.py match [--apply]          # photo matching over all hashed listings (dry run by default), by distance, with tier 2's matches for review
python manage_photos.py low-share                # photo merges below the share now needed: confirm or reject each
python manage_photos.py floorplans --dry-run      # listings whose floorplans are not stored yet; without --dry-run, queue them
python manage_photos.py floorplan-walls          # map the walls of floorplans stored without a map; --all to redo every map
python manage_photos.py floorplan-areas --dry-run  # read the floor area printed on stored plans; without --dry-run, store it
python manage_photos.py floorplan-areas --without-total  # read again the plans that gave only their rooms' sum or nothing
python manage_photos.py floorplan-areas --garage-unknown  # read again plans with a garage read before Alembic 043
python manage_photos.py floorplan-rooms --dry-run  # read the rooms of stored plans; without --dry-run, store them
python manage_photos.py floorplan-graphs --limit 500  # which rooms open into which, by Claude (ANTHROPIC_API_KEY)
python manage_photos.py floorplan-graphs --dry-run  # how many plans are left and their cost; sends nothing
python manage_photos.py embed --dry-run          # count the stored photos still to embed for tier 2; without --dry-run, embed them
python manage_photos.py floorplan-report         # how well the plans of labelled pairs overlay, to set floorplan.min_overlay
python manage_photos.py embed-report             # how similar the photos of labelled pairs are, to set tier 2's threshold
python manage_photos.py floorplan-match [--apply]  # floorplan matching over all listings with a wall map (dry run by default)
```

At most 20 houses can be watched, and at most 10 can be in a hot window at once (`MAX_WATCHED_HOUSES` and `MAX_HOT_HOUSES` in `db/repositories/watchlist.py`).

### Setting up watchlist pushes

ntfy (`binwiederhier/ntfy`) and Caddy run beside the worker in production (`docker-compose.prod.yml`, `Caddyfile`). Caddy serves ntfy over HTTPS for the phone and gets its Let's Encrypt certificate by itself; the worker posts to ntfy over the Docker network. Anonymous access is denied, and the worker and each phone have their own user and token. One-time setup:

1. Point a DNS A record such as `ntfy.example.com` at the VPS, and open ports 80 and 443 in the VPS firewall.
2. Add the GitHub Actions secrets `NTFY_DOMAIN` (`ntfy.example.com`) and `PUBLIC_IP` (the VPS's public IPv4 address, from `curl -4 ifconfig.me` on the VPS), and deploy. Caddy fetches the certificate on start. It binds ports 80 and 443 on `PUBLIC_IP` only, so it can share the VPS with another listener on 443 at a different address, such as `tailscale serve` on the tailnet address.
3. On the VPS, create the users, their access and their tokens. Users and tokens live in the `ntfy_data` volume, so deploys keep them:

   ```bash
   cd /opt/movepaser
   dc() { docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml "$@"; }
   dc exec ntfy ntfy user add movepaser                      # asks for a password; the worker uses its token
   dc exec ntfy ntfy user add phone                          # the phone app signs in with this one
   dc exec ntfy ntfy access movepaser movepaser-watchlist write-only
   dc exec ntfy ntfy access phone movepaser-watchlist read-only
   dc exec ntfy ntfy token add --label=worker movepaser      # prints tk_...: the worker's NTFY_TOKEN
   dc exec ntfy ntfy token add --label=android phone         # the phone's own token, for other clients
   ```

4. Add the secrets `NTFY_TOPIC` (`movepaser-watchlist`) and `NTFY_TOKEN` (the worker's `tk_...`), then run the deploy workflow again.
5. In the ntfy Android app, add the user `phone` with its password for `https://ntfy.example.com`, then subscribe to `movepaser-watchlist` on that server. A self-hosted server delivers through the app's own connection rather than Firebase.

Until step 4, every scrape logs `Watchlist pushes are off: NTFY_TOPIC is not set` and sends nothing. Once the topic is set, the first push step sends the changes of the last 7 days that were never pushed.

### Preparing the server for tier 2 photo matching

Tier 2 compares photos by embeddings from a small image model, stored with pgvector in PostgreSQL. PostgreSQL runs on the VPS itself, not in a container, so both one-time steps are taken there (NFR-12):

1. A swap file, so a memory peak while the model runs slows the VPS down instead of killing a process. The VPS has 7.7 GiB of memory, and the swap file is 4 GiB, used only under pressure:

   ```bash
   fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
   grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
   echo 'vm.swappiness=10' > /etc/sysctl.d/99-movepaser-swap.conf && sysctl -p /etc/sysctl.d/99-movepaser-swap.conf
   ```

2. pgvector for the server's PostgreSQL major version (`postgresql-17-pgvector` from the PostgreSQL apt repository, 0.8.7 in November 2026), and the extension created in the movePaser database by the `postgres` superuser. Revisions that add vector columns then find it there, whatever rights the application's own database user has:

   ```bash
   apt-get install -y postgresql-17-pgvector
   cd /opt/movepaser && DB=$(grep -E '^DB_NAME=' .env.prod | cut -d= -f2- | tr -d '"\r')
   sudo -u postgres psql -d "$DB" -Atc "CREATE EXTENSION IF NOT EXISTS vector" \
     -c "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
   ```

CI runs its PostgreSQL from `pgvector/pgvector:0.8.7-pg17`, the same versions, and `tests/integration/test_pgvector.py` checks the extension: cosine distance, and an HNSW index on 384-dimension vectors. After an upgrade of the package, `ALTER EXTENSION vector UPDATE` in the movePaser database moves the extension to the new version.

### Management API

A small FastAPI app (`api/`, started by `run_api.py`) runs as a second container from the worker's image (`api` in `docker-compose.prod.yml`) and calls the same repositories as the CLIs. It publishes no port: Caddy serves it over HTTPS at `https://<NTFY_DOMAIN>/api/`, beside ntfy. Every route but the health check needs the bearer token from `API_TOKEN`, each client address gets 30 requests a minute (then 429 with `Retry-After`), listing IDs must be digits only, and every write is logged with its route and outcome (`logger: api.audit` in Loki). The watchlist routes run the same commands as `manage_watchlist.py` (`db/watchlist_commands.py`), so they follow the same rules and limits.

1. Make a token: `openssl rand -hex 32`. A token under 32 characters is ignored, and the API then answers every route but the health check with 503.
2. Add it as the GitHub Actions secret `API_TOKEN` and deploy.
3. Check it:

   ```bash
   curl https://ntfy.example.com/api/health                       # {"status":"ok"}, no token needed
   curl -H "Authorization: Bearer $API_TOKEN" https://ntfy.example.com/api/watchlist
   ```

The watchlist routes (a house is named by any of its listing IDs):

| Route | Body | Does |
|---|---|---|
| `GET /api/watchlist[?all=true]` | | watched houses with their listings, agents, prices and statuses |
| `POST /api/watchlist` | `{"listing_id": "123456789", "reason": "auction soon", "every": "8h"}` | watch the house (201), or update its reason and interval (200) |
| `PATCH /api/watchlist/{listing_id}` | `{"every": "4h"}` | change the interval (at least `1h`) |
| `PUT /api/watchlist/{listing_id}/hot` | `{"until": "2026-12-03"}` (or `2026-12-02T18:00`, `48h`) | check it hourly until then |
| `DELETE /api/watchlist/{listing_id}/hot` | | back to its own interval |
| `DELETE /api/watchlist/{listing_id}` | | stop watching; the entry is kept |

```bash
curl -X POST -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
     -d '{"listing_id": "123456789", "reason": "auction soon"}' https://ntfy.example.com/api/watchlist
```

A listing that is not part of a watched house gets 404, the house limits 409, invalid input 422, and a new listing whose page cannot be read 502 (or 422 when Rightmove has no page for the ID, the agent removed it, or it names no agent). Every answer carries an `outcome` (`added`, `updated`, `not_watched`, `limit_reached` ...), which the write log records as `result`.

The searches of the daily scrape are rows of `search_areas` (Alembic `030`, seeded with the six searches that used to be written into `scraper/search_urls.py`). The scrape reads the enabled rows when it starts and builds each URL with `build_url()`, so a change through the API applies from the next daily scrape:

| Route | Body | Does |
|---|---|---|
| `GET /api/search-areas` | | every search with its region, cap, bedrooms, types, whether it runs, and its URL |
| `POST /api/search-areas` | `{"area": "Reading", "region_id": 1114, "max_price": 400000}` (+ `min_bedrooms`, `max_bedrooms`, `property_types`, `enabled`, `name`, `notify`) | add a search (201), 409 if there is one of its name |
| `PATCH /api/search-areas/{name}` | `{"enabled": false}`, `{"max_price": 425000}`, `{"notify": true}` or several | pause or resume a search, change its cap, switch its email on or off |

A search is named after its area. An area may have more, each with a `name` of its own: `Reading-2-bed-semis` and `Reading-2-bed-terraces` (Alembic `067`) ask for semi-detached and terraced houses of 2 bedrooms (`min_bedrooms` and `max_bedrooms` 2), beside Reading's own search for houses of 3 or more. They are quiet (`notify` false): their listings are scraped, stored and valued like any other and left out of the daily email, unless their house is watched or a search that notifies finds them too. `PATCH` with `{"notify": true}` brings in their changes from then on. `search_listings` says which searches found each listing. `area` is the name in Rightmove's search URL (`displayLocationIdentifier` without `.html`), and the region ID is copied from that URL: `locationIdentifier=REGION%5E1114` is 1114. A value Rightmove would not take is refused with 422 and the table's checks hold the same rules.

The tunables are settings, changed without a deploy. The ones no single task owns are rows of `app_settings` (Alembic `031`): the photo-match thresholds, the white-canvas share, the frequency limit, the location tolerances, the flag phrases and the push look-back. Their defaults stay in the code (`db/app_settings.py`), a missing row means the default, and a stored value is checked when it is read: one the rules refuse is ignored with a warning (`Setting in app_settings ignored` in Loki), so a bad row cannot stop a run. The watchlist check's own settings stay in its schedule's `task_payload`, and secrets stay in the environment. The settings routes show and change both:

| Route | Body | Does |
|---|---|---|
| `GET /api/settings` | | every setting: its default, the value the next run uses, the stored value, and why a stored value is not used |
| `GET /api/settings/{key}` | | one setting |
| `PUT /api/settings/{key}` | `{"value": 0.6}` | change it; 422 with the rule when the rule refuses the value, and nothing changes |
| `DELETE /api/settings/{key}` | | back to the default |

| Key | Default | Rule |
|---|---|---|
| `photo.max_hash_distance` | 8 | whole number, 0 to 16 |
| `photo.min_pairs` | 2 | whole number, 1 to 10 |
| `photo.frequent_hash_dwellings` | 5 | whole number, 2 to 100 |
| `photo.white_canvas_share` | 0.5 | more than 0, at most 1 |
| `photo.wide_candidate_metres` | 200 | more than 0, at most 1000 |
| `photo.merge_min_share` | 0.5 | more than 0, at most 1 |
| `floorplan.min_overlay` | 0.5 | more than 0, at most 1 |
| `embedding.min_similarity` | 0.85 | more than 0, at most 1 |
| `location.latitude_tolerance` | 0.0003 | more than 0, at most 0.005 |
| `location.longitude_tolerance` | 0.0005 | more than 0, at most 0.01 |
| `flags.phrases` | the five phrases above | up to 20 phrases of words, stored in lower case; `[]` turns them off |
| `push.look_back_days` | 7 | whole number, 1 to 30 |
| `valuation.calibration` | 1 (none) | more than 0.5, at most 1.5; `manage_sold_prices.py backtest --calibrate` measures and stores it, and every valuation reads it |
| `valuation.sale_weight` | 0 (the asking price, unmoved) | from 0 to 1; stored by `backtest --calibrate` |
| `valuation.sale_shift` | 1 | more than 0.8, at most 1.2; likewise |
| `valuation.works_inflation` | 0.05 | from 0 to 0.3: a year's rise in building costs, applied to the dictionary's works from their `priced_on` |
| `watchlist_check.*` | see `PAYLOAD_KEYS` | the check's own rules, and `active_from` before `active_until` |

A change applies at the next run, with no restart: the scrape reads the settings when it connects, each image task when it matches photos, each push step and each email when they start, and the scheduler copies the schedule's payload into each check it enqueues (a check already queued keeps its payload). Every change is logged as `Setting updated` or `Setting reset` with the value before and after.

Viewings and their photos (FR-11.9, `api/viewings.py`) go through the same repository as the rest of phase 10:

| Route | Body | Does |
|---|---|---|
| `POST /api/viewings` | `{"listing_id": "123456789", "viewed_on": "2026-12-13"}` (+ `attendees`, `impression`, `notes`) | record a viewing of the house (201), 404 `no_house` when no house is known for the listing |
| `GET /api/viewings?listing_id=` | | the house's viewings, newest first, each with its number of photos |
| `POST /api/viewings/{viewing_id}/photos` | multipart: one or more `files` | upload photos (201 when one was stored, else 200): stored, skipped, failed and undated, by file name |
| `GET /api/viewings/{viewing_id}/photos` | | the viewing's photos, in the order they were taken, with their times |
| `PATCH /api/viewings/{viewing_id}/photos/{photo_id}` | `{"room_kind": "bathroom", "caption": "Stain above the shower"}` | the room the photo shows (the floorplan reader's room kinds) or the place outside (`front`, `rear`, `side`, `garden`, `roof`), and a caption; a field left out stays, `null` clears it |

Upload the photos straight from a phone or a PC, up to 20 a request and 25 MB each; Caddy lets requests to `/api/viewings/*` run to 200 MB, where every other route stays at 64 KB:

```bash
curl -H "Authorization: Bearer $API_TOKEN" -F "files=@IMG_0001.jpg" -F "files=@IMG_0002.jpg" \
     https://<domain>/api/viewings/7/photos
```

A file name the viewing holds already is skipped, so sending a folder again stores nothing. The photos go to their own bucket, `viewing-photos` (`MINIO_VIEWING_BUCKET`), which the API creates on the first upload with no access policy, and refuses to use (503 `storage_unavailable`) if it has one: the listing photos' bucket allows anonymous reads, and viewing photos must not. No answer carries a URL or a photo, so the API container needs MinIO's credentials (`docker-compose.prod.yml`) and FastAPI reads uploads with `python-multipart`.

Findings (FR-11.9, `api/findings.py`) go through the same repository as `manage_viewings.py`. A finding names the photos that show it by id or file name, among the photos of the house's viewings:

| Route | Body | Does |
|---|---|---|
| `GET /api/findings?listing_id=` | | the house's findings, oldest first, each with its photos' ids, and its estimate (`low`, `high`, `provisional` and `why`) |
| `POST /api/findings` | `{"listing_id": "123456789", "category": "roof", "severity": "moderate", "description": "Slipped tiles"}` (+ `room_kind`, `fix`, `cost_low`, `cost_high`, `specialist`, `optional`, `status`, `viewing_id`, `photos`) | record a finding (201); one cost figure stands for both |
| `PATCH /api/findings/{finding_id}` | `{"status": "dismissed"}`, `{"cost_high": 1200, "photos": ["IMG_0002.jpg"]}` | change it; a field left out stays, `null` clears an optional one, `photos` are added |
| `POST /api/findings/import[?dry_run=true]` | `{"listing_id": "123456789", "viewing": 7, "findings": [...]}` | an assessment in `manage_viewings.py import`'s format, all of it or none (201 when one was stored, else 200); one the house holds already is skipped |

A photo or viewing not of the house, a cost's figures the wrong way round or an unknown room kind is refused with 422 `invalid`, and nothing is stored; an import names every problem by the finding's number.

Every answer is built from a declared model (`api/schemas.py`), so FastAPI checks it before it is sent and `/api/docs` shows each route's answers with their fields. Times are London time with their offset (a zero offset is written `Z`), and a listing's `is_auction` is `null` until it has been read. A field can be added without a new API version; renaming or removing one breaks clients, and `tests/unit/api/test_contract.py` fails when that happens.

Every route is also in a [Bruno](https://www.usebruno.com) collection in `bruno/`. Open the folder in Bruno, copy `bruno/.env.sample` to `bruno/.env` (git ignores it) and fill in the base URL and the token, then choose the Production environment and set `listingId` there. The settings requests use `settingKey`, `photo.white_canvas_share` unless you set another, the photo requests `viewingId` and `photoId`, and the finding change `findingId` (`1` unless you set another); Bruno sends an upload's files from Body > Multipart Form. The requests inherit the token from the collection; Health sends none.

`API_DOCS=true` in the container's environment serves the OpenAPI schema and docs at `/api/docs`; they are off by default, because they need no token. An ntfy topic named `api` would be hidden behind the API, so the topic must have another name.

---

## Project Structure

```
movePaser/
├── api/                             # management API (phase 9): token, rate limit, write log, health, watchlist,
│                                    # search area, settings, viewing and finding routes
├── run_api.py                       # serves the API with uvicorn (the `api` container)
├── bruno/                           # Bruno collection of the API routes (token in bruno/.env, git-ignored)
├── scraper/
│   ├── pages/                       # Page Object Model (search + detail)
│   ├── services/                    # ScraperService, state/scrapes services
│   ├── utils_pom/                   # page_signals, hash_utils, url_utils
│   ├── search_urls.py               # search definitions and the URL builder (FR-10.7); rows in search_areas
│   └── property_parser.py           # detail-page extraction
│
├── db/
│   ├── database.py                  # asyncpg connection + property snapshots
│   ├── property_state_v2.py         # two-phase scrape state machine
│   ├── property_scrapes.py          # per-attempt audit trail
│   ├── init_test_db.py              # CI bootstrap: alembic stamp + upgrade + seed
│   ├── seed_test_data.sql           # fixtures for email integration tests
│   ├── matching.py                  # matcher: new listing vs candidates, merge on MATCH
│   ├── photo_matching.py            # photo matching after the image task (pHash, tier 1)
│   ├── floorplan_matching.py        # floorplan matching after the floorplan task: POSSIBLE by FLOORPLAN
│   ├── embedding_matching.py        # tier 2: two listings' photos by the cosine of their embeddings
│   ├── app_settings.py              # the cross-cutting settings: keys, rules, code defaults (FR-10.4)
│   ├── estimate_price.sql           # valuation: neighbour_comps, sold_comps, estimate_price,
│   │                                # refurb_estimate, offer_price (run again after a change)
│   ├── watchlist_commands.py        # watchlist add/rm/hot/interval, shared by the CLI and the API
│   ├── repositories/                # agents, listings, dwellings (merge/split), matches,
│   │                                # relations (relist/duplicate), verdicts, viewings, watchlist, push_log,
│   │                                # sold_prices (Price Paid, coordinates, HPI), epc (certificates, matching),
│   │                                # backtest (sold listings linked to their sales, valued as at agreement)
│   ├── create_properties_view.sql   # latest_properties_with_full_location, one row per house
│   │                                # (re-apply after Alembic 023: the views gain `verdict`)
│   ├── create_context_views.sql     # properties_summary_market (uses place_transitions), one row per house
│   ├── migrate_place_transitions.sql + seed_place_transitions.sql  # context-views feature
│   ├── hierarchical_helpers.sql     # v_addresses_full + helpers (apply manually)
│   └── queries.sql / normalized_queries.sql  # reference SELECTs
│
├── alembic/
│   └── versions/                    # 001-015: hierarchy, cleanup/freshness
│                                    # schedules, FK CASCADE, property_id widen,
│                                    # statuses consolidation, four vestigial
│                                    # tables dropped (counties/towns/postcodes/
│                                    # sent_notifications), consolidated baseline
│                                    # (012 = the entire current schema,
│                                    # idempotent; init_schema() was deleted),
│                                    # 013 = fix cron double-fire,
│                                    # 014 = v_property_latest view
│                                    # (single source of truth for the
│                                    # "latest snapshot per property"
│                                    # DISTINCT ON shape, replacing three
│                                    # inline copies),
│                                    # 015 = claim_next_task() PG function
│                                    # (the FOR UPDATE SKIP LOCKED claim
│                                    # contract lives in one place,
│                                    # introspectable from psql),
│                                    # 019 = rename to the listing vocabulary
│                                    # (properties -> listing_snapshots,
│                                    # property_state -> listing_state,
│                                    # property_scrapes -> listing_scrapes,
│                                    # property_id -> listing_id,
│                                    # v_property_latest -> v_listing_latest),
│                                    # 020 = freshness audit batch 100 -> 250
│                                    # 021 = dwellings, agents, listings,
│                                    # watchlist, matches, image hashes,
│                                    # push log, v_dwelling_latest; one
│                                    # dwelling per existing listing
│                                    # 022 = watchlist_check every 15 min
│                                    # 023 = dwelling verdicts
│                                    # 024 = listing_matches.photos_compared
│                                    # 025 = repair run-together addresses
│                                    # 026 = v_listing_history
│                                    # 027 = a database built by migrations
│                                    # gets production's column types and
│                                    # rules (no change on production)
│                                    # 028 = freshness audit batch 250 ->
│                                    # 1500, 5 requests at a time
│                                    # 029 = listing_snapshots.is_auction
│                                    # 030 = search_areas, seeded with the six searches
│                                    # 031 = app_settings, the cross-cutting tunables
│                                    # 032 = stored sizes implausible for the bedrooms
│                                    #       become unknown
│                                    # 033 = listing_matches.status gains 'neighbour'
│                                    # 034 = listing_floorplans
│                                    # 035 = listing_floorplans.walls, the wall-line maps
│                                    # 036 = listing_matches: basis FLOORPLAN and
│                                    #       floorplan_score
│                                    # 037 = listing_floorplans.area_sqft and area_source,
│                                    #       the floor area read from each plan
│                                    # 038 = listing_image_embeddings, one DINOv2 vector per
│                                    #       photo, for tier 2
│                                    # 039 = removed listings' snapshots take the address they
│                                    #       had before (lost until 20 June 2026)
│                                    # 040 = listing_floorplans.rooms, the rooms read from
│                                    #       each plan
│                                    # 041 = listing_matches.floorplan_rooms and
│                                    #       floorplan_rooms_verdict: plans by their rooms
│                                    # 042 = listing_matches.embedding_score: tier 2
│                                    #       matches stored for review
│                                    # 043 = listing_floorplans.living_area_sqft: the floor
│                                    #       area less the garage and porch
│                                    # 044 = listing_floorplans.area_garage_sqft, the
│                                    #       garage's printed area
│                                    # 045 = listing_floorplans.area_with_parts_sqft: the
│                                    #       total with outbuildings and low space
│                                    # 046 = viewings, viewing_photos, findings and
│                                    #       finding_photos (FR-11)
│                                    # 047 = v_plan_sizes, the size and living area a
│                                    #       listing's plans give it, for estimate_price
│                                    # 048 = sold_prices and house_price_index (FR-12)
│                                    # 049 = sold_prices.postcode_retired
│                                    # 050 = epc_certificates and epc_postcodes (FR-12.2)
│                                    # 051 = sold_prices.area_code, the local authority (FR-12.6)
│                                    # 052 = schedule row sold_prices_update_weekly (FR-12.8)
│                                    # 053 = dwellings.sale_type, a house's type set by hand
│                                    # 054 = valuation_backtest, estimates against real sale prices
│                                    # 055 = valuation_backtest.typical_m2, the usual area of houses like it
│                                    # 056 = house_condition_levels/_phrases, the condition dictionary
│                                    # 057 = construction in it, and priced_on for the works' inflation
│                                    # 058 = patterns in it, and the use converted (flats, HMO)
│                                    # 059 = epc_certificates' built form and rooms, to size a house
│                                    # 060 = an index on their postcode sector, for a house's street nearby
│                                    # 061 = listing_floorplans.room_graph, which rooms open into which
│                                    # 062 = house_condition_set, a condition or layout set by hand; 2+1 phrases
│                                    # 068 = is_auction on stored lots listed as private sales
│
├── workers/
│   ├── postgres_worker.py           # LISTEN/NOTIFY task runner
│   ├── embedding_tasks.py           # tier 2 embeddings: starts the child process per batch of photos
│   ├── embed_child.py               # the only process that loads ONNX Runtime and the model
│   ├── scheduler.py                 # in-DB cron
│   ├── task_handlers.py             # scraper/geocoding/email/image/floorplans/embedding/cleanup/
│   │                                # freshness_audit/watchlist_check/sold_prices_update dispatch
│   ├── freshness_audit.py           # HTTP-only daily check for stale completed properties
│   ├── watchlist.py                 # 15-minute light check of watched houses
│   ├── sold_prices_update.py        # weekly: the month's Price Paid file, EPC areas, the HPI, calibration
│   ├── push/                        # ntfy pushes for watched houses
│   │   ├── content.py               # title and message of a push
│   │   ├── ntfy.py                  # JSON publish with retries
│   │   └── step.py                  # push step at the end of each scrape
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
├── utils/
│   ├── price_paid.py                # Land Registry Price Paid files: parse, district, download
│   ├── epc.py / epc_api.py          # EPC certificates: address matching, bulk files, the register's API
│   ├── hpi.py                       # UK House Price Index full file reader
│   ├── floorplan_*.py, room_comparison.py, photo_fingerprint.py, image_embedding.py  # matching
│   └── sizes.py, address_parts.py, description_flags.py, viewing_photos.py, ...
│
├── manage_*.py                      # CLIs: dwellings, photos, watchlist, viewings, sold_prices, scheduler, ...
├── tests/                           # unit | integration | e2e
├── .github/workflows/               # ci.yml + deploy-production.yml
├── docker-compose.yml | Dockerfile
├── docker-compose.prod.yml          # production overrides + ntfy, Caddy and the API
├── Caddyfile                        # HTTPS for ntfy, and for the API under /api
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
| Backups | `backup_database.sh` (by hand, and before every deploy) and `restore_database.sh`; the moving of a local database to the VPS: [docs/DATABASE_BACKUP_RESTORE_GUIDE.md](docs/DATABASE_BACKUP_RESTORE_GUIDE.md) |
| Project history | [DEVELOPMENT.md](DEVELOPMENT.md) |

---

## Lessons learned (real bugs, real fixes)

Each item below was a real production bug, traced to root cause, fixed, and guarded by a regression test:

- **Two parallel implementations of "is removed"** drifted apart. The scraper service called `PropertyDetailPage.is_removed()` *before* `extract_details()`, so a fix to the parser-side check did nothing. Resolution: extract `has_property_details()` into `scraper/utils_pom/page_signals.py` and have both callers use it. The duplication is what allowed the bug.
- **Email Summary line miscount** vs card badges, because the subject counted by raw `change_type` while badges applied extra logic. Resolution: a single `summarize_badges()` derived from a `primary_badge` property — the subject, body Summary, and card render all read from the same model.
- **The change-detection short-circuit hid badge transitions**. Phase 2 compared the new content hash to `listing_state.scrape_hash`, but Phase 1 *overwrites* that hash with the latest card state — so legitimately "badge appeared, then was removed" sequences could be silently swallowed. Resolution: drop the short-circuit; `has_changes()` against the last snapshot is the only authority.
- **Sidebar widget lozenges misattributed to the main listing**. Two active Reading properties shipped emails badged `SOLD STC` / `UNDER OFFER` because `get_status()` used broad selectors (`span[class*="sold"]`, `*[class*="propertyStatus"]`) and substring keyword matching, both of which matched the "Recently sold & under offer — See similar nearby properties" widget. Resolution: drop the broad selectors, use exact-phrase matching for the canonical status set, and run the lozenge scan inside JS with an ancestor walk that excludes any candidate inside a similar-properties subtree (decision #7).
- **`NEW HOME` lozenge ordering produced spurious `BACK TO MARKET` emails**. After the scope-aware scan landed, the JS returned the *first* lozenge it found. Listings render `NEW HOME` first and `SOLD STC` second, so the parser recorded `status=NULL`, change-detection saw `previous_status=SOLD STC` → `status=NULL`, and `is_back_to_market` fired. Resolution: return *all* surviving candidates from the JS scan; Python picks the first one whose text matches the canonical status set.
- **Address cross-town merge ("Lincoln Road" Reading → Stevenage)**. A new Reading listing parsed with a partial postcode (`RG2`) which the parser correctly leaves as `NULL`; the address lookup then fell through to a "single canonical row" fallback in `get_or_create_address` and silently merged the property into the only existing `Lincoln Road` row, which happened to be in Stevenage. Resolution: the fallback now requires the canonical row's `places.name` to appear as a whole token in the new `full_address` before merging. Cross-county merges fail the check and a fresh row is created.
- **One listing's snapshots spread over several address rows**. A street is stored as one address row per postcode, and every new snapshot looked its address up from scratch. On a street with several postcode rows a later snapshot could land on another row: one matched through a shared map pin, or a fresh row that the geocoder then merged into the row of the postcode nearest its pin. A check in November 2026 found 107 listings split this way, and two whose first snapshot had joined a street of the same name in another district (Kings Road and Queens Road in Caversham rather than central Reading). Resolution: a step 0 in `get_or_create_address` reuses the address row of the listing's latest snapshot while the street text is unchanged (case and spacing ignored), and a one-off SQL update points each listing's older snapshots at its latest address.
- **Address parts run together**. Some listing pages give the address with no separator between its parts, so "Briants AvenueCavershamReadingBerkshire" was stored as the display address, as the building and as the house's street, and street comparison failed for those houses. Resolution: the scraper puts the commas back (`tidy_address` in `scraper/extractors/address.py`: line breaks become commas, a postcode run onto the last word is split off, and an address with no comma is split where a word of three or more lower-case letters runs into a capitalised word, which keeps McDonald and MacGregor whole), and Alembic `025` applied the same rule to the stored addresses and dwelling streets.
- **Obfuscated CSS classes rotated mid-deploy and ate the description field**. The four `data-testid` + obfuscated-class selectors for the description block all missed on a freshly-listed property; the email shipped with an empty body. Resolution: add a heading-based JS fallback (`<h3>Description</h3>` then walk siblings for a >80-char text block) and a `__PAGE_MODEL.data` walk for `description`/`text`/`summary` pointers. Selectors first, structural fallbacks second.
- **Non-success scrape outcomes were invisible to SQL**. Watchdog timeouts only updated `listing_state.scrape_status`; the same applied to `Target crashed`. `SELECT * FROM listing_scrapes WHERE scrape_status='failed' AND scraped_at > now() - interval '7 days'` returned zero rows on days when both had fired. Resolution: write a `listing_scrapes` row from both paths so the audit feed groups cleanly by error category (decision #9).
- **Nightly cleanup blocked by orphaned `task_chains` rows**. The first cleanup run logged `FAILED — task_chains_parent_task_id_fkey ... Key (id)=(312) is still referenced from table "task_chains"`. Tasks that crash before `handle_task_completion()` leak their chain row, and the FK with no `ON DELETE` clause turns them into a permanent block. Resolution: migrate the FK to `ON DELETE CASCADE` (Alembic `004`). Per-step transaction isolation in the handler meant only this one step rolled back; the other five tables purged cleanly.
- **Removed properties stuck at last-known-good snapshot forever**. The two-phase pipeline only re-scrapes when Phase 1 sees a changed card hash — but Rightmove drops removed listings from search results, so they never trip Phase 1. A SQL audit found 666 "ON SALE in DB" properties with `last_checked_at` >7 days old; a sample of three included two actually-removed and one actually-SOLD STC. Resolution: a separate `freshness_audit` worker that walks the oldest `completed` properties daily via plain HTTP and re-queues anything that drifted (decision #11).
- **Removed-snapshot card rendered "Location not available"**. `_handle_removed_property` inherited `full_address` but not `address_id`, and `get_or_create_address(building=None, place_id=None, display_address=...)` has an early-out that returns None when both `building` and `place_id` are absent — so the snapshot was written with `address_id=NULL`, the email's `LEFT JOIN addresses` returned NULL, and the template fell through to "Location not available". Resolution: inherit `address_id` directly and let `insert_property()` short-circuit the resolver when a pre-resolved id is in the data dict.
- **`Badge.REMOVED` only fired on 1 of 6 cards in the same email batch**. Removed snapshots have `price=NULL`, which the SQL change_type classifier flags as `'price_change'` (`NULL IS DISTINCT FROM previous_price`). The PRICE_CHANGE branch had no REMOVED arm, so 5 of 6 cards fell through to `Badge.UPDATED` (which the template doesn't render). Resolution: move the `is_off_the_market` check above EVERY change_type branch — terminal status outranks everything else. The misnamed `is_removed` was later renamed to `is_off_the_market` in the statuses consolidation.
- **Two near-synonym status rows accumulated**. `statuses` had both `'removed'` (set by the scraper) and `'OFF THE MARKET'` (set by a legacy detector removed in commit `94ffbca` but the row was orphaned). Resolution: Alembic `007` redirects properties from id=5 to id=4, renames id=4 to `OFF THE MARKET`, deletes id=5. Application code, badge styles, template, suppression SQL, and tests all updated to the single canonical name.
- **Triple schema drift causing recurring CI failures**. The schema lived in three places — Alembic migrations, a 395-line `init_schema()` Python method, AND 24 standalone `db/migrate_*.sql` files. Each table drop required cleaning all three. We missed `idx_postcodes_postcode` after Alembic 010 dropped the `postcodes` table; CI failed on `relation "postcodes" does not exist`. Two days later the same shape repeated for an `idx_counties_name` left behind from Alembic 008. Resolution: consolidate the whole schema into `alembic/versions/012` (idempotent baseline), delete `init_schema` and 16 obsolete `db/migrate_*.sql` files, wire `init_test_db.py` to use Alembic for fresh databases (decision #12). One source of truth, one place to edit.
- **PostgresSyntaxError "cannot insert multiple commands into a prepared statement"** on first attempt at the consolidated baseline. asyncpg's prepared-statement protocol — which SQLAlchemy's `text()` always routes through — rejects multi-statement SQL strings. The original draft packed ~10-15 CREATE statements into one block per `op.execute(text(sql))` call. Resolution: a small `_split_statements()` helper that respects `$$ ... $$` function bodies (the semicolons inside trigger function bodies must NOT split the statement) — 8 unit tests pin its behaviour so the trap is documented and guarded.
- **CI integration tests exposed two long-latent bugs once the schema setup finally worked**. After init_test_db.py was fixed to use Alembic, integration tests ran end-to-end for the first time in a while — and two old tests in `test_task_handlers.py` immediately broke. The first patched `scraper.run_v2_pom.main` with a bare `AsyncMock()` (no `return_value`); the handler's `**(scrape_stats or {})` then called `AsyncMock.keys()` which returns a coroutine. The second had no test isolation against the duplicate-task-detection in `enqueue_task` — a stale `geocoding` row from an aborted run made `assert geocoding_task_id is not None` fail. Resolution: pass `return_value={}` to satisfy the handler contract; pre-clean pending geocoding tasks before the test runs. Both fixes carry a comment explaining the trap.
- **Cron schedules firing twice every day**. `task_queue` had two `cleanup` rows one minute apart (03:01:32 + 03:02:32) and two `freshness_audit` rows (08:00:41 + 08:01:41). The 60s scheduler loop normally lands a few seconds after the cron point; `update_next_run_time` passed the OLD `last_run_at` (yesterday) to `calculate_next_cron_run`. The walk traversed 1000 minutes from yesterday 03:01 without matching `0 3 * * *`, fell through to a fallback formula that returned **today 03:00:00** — already in the past — and the next 60s tick fired the same schedule again before the row finally settled at tomorrow 03:00. Resolution: Alembic `013` rewrites the function to pass `now()` (semantically what "next firing after current moment" means for cron) and uses `GREATEST(last_run_at, now()) + interval` for interval schedules to prevent the same shape there.
- **Task-queue dedup silently never matched in-flight tasks**. `enqueue_task` in `workers/task_queue.py` had an inline `EXISTS` check filtering on `status IN ('pending', 'processing')`. The schema's CHECK constraint allows `('pending', 'claimed', 'completed', 'failed')` — `'processing'` was renamed to `'claimed'` when the worker switched to atomic claim, but the dedup filter never followed. Result: duplicates enqueued while a worker was holding a task as `'claimed'` slipped past dedup entirely, polluting the queue with `'pending'` duplicates that fired right after the real task finished — extra scrape work, extra emails, hidden by the fact that the dedup check returned `False` (correctly indicating no `'processing'` rows existed). The bug also escaped notice because the same EXISTS SQL existed twice (an orphan, well-structured copy in `utils/task_deduplication.py` with zero callers, and the inline copy in `enqueue_task`) — so neither half was getting maintained as the single source of truth. Resolution: fix the status filter to `('pending', 'claimed')`, delete the orphan callables (`generate_task_hash`, `enqueue_task_deduplicated`), and make `enqueue_task` delegate to `utils.task_deduplication.is_task_pending` so the contract lives in exactly one place. Unit tests pin both the SQL shape (`'processing'` is explicitly forbidden in the rendered query) and the delegation (a mock on `is_task_pending` must be awaited from `enqueue_task` when `check_duplicate=True`).
- **`NEW` badge on a card that said "Reduced on: today"**. Property 92211792 arrived with a green `NEW` badge directly above `Reduced on: 08/10/2026`. The SQL classifier labels any first snapshot `'new'` (`prev.id IS NULL`), and the NEW branch of `primary_badge` / `property_card.html` only checked status, never `reduced_on`. "First time *we* saw it" is not "first time it was listed": a price cut is often exactly what drops a listing into a search's price range, so the reduction was the actionable news and the badge hid it. Resolution: `PropertySnapshot.is_reduced_before_tracking` turns a first snapshot with a recent `reduced_on` into `Badge.PRICE_REDUCED` (rendered without "was £X", since the previous price is unknown); inactive statuses still outrank it. Because Rightmove keeps showing "Reduced on" for months, the rule only fires within `RECENT_REDUCTION_WINDOW` (7 days), measured from the snapshot's `created_at` rather than send time so a delayed email can't flip the badge; an unparseable date falls back to `NEW`.
- **Re-listed property rendered as `STATUS: None (was OFF THE MARKET)`**. Property 168466874 went `SOLD STC` (7 Feb) → `OFF THE MARKET` (17 Jul) → re-listed with no lozenge, `status=NULL` (15 Oct). The suppression SQL correctly hid the expected `SOLD STC → OFF THE MARKET` step, and the re-listing correctly classified as `'status_change'`, but `is_back_to_market` only recognised `SOLD` / `UNDER OFFER` / `RESERVED` as prior inactive states. With no other arm matching a NULL status, the card fell through to the raw `STATUS: {{ status }} (was {{ previous_status }})` fallback, and Jinja printed `None`. A fallen-through sale coming back is the most actionable back-to-market alert there is, and it was the one the badge missed. Resolution: add `OFF THE MARKET` to the prior-status set in `is_back_to_market` (card and summary both follow, via `primary_badge`), and render a NULL status as `AVAILABLE` in the fallback badge so `None` can never reach an email again.

---

## What I'd improve next

Honest priorities, given more time:

- **Split `db/database.py`** (now ~870 lines after the init_schema removal and four lookup-table drops, but still ~30 methods on one class) into focused repositories matching the existing `workers/email/` and `workers/geocoding/` patterns. Decision #12 took ~395 lines out by deleting init_schema; the remaining method ladder is the next target. Tests would be cheaper and changes would be lower-risk.
- **Finish the `print()` → `logger` migration**. In flight: `workers/postgres_worker.py`, `workers/freshness_audit.py`, `scraper/run_v2_pom.py`, `utils/task_deduplication.py`, `db/property_state_v2.py` are already on `python-json-logger` (the structured logs feed Loki/Grafana with `extra={...}` fields like `listing_id`, `task_id`, `worker_id`). Ruff in CI enforces `T201` (no new `print()`); the `[tool.ruff.lint.per-file-ignores]` table in `pyproject.toml` lists the 18 files still on legacy prints — that list IS the backlog, deleted entry-by-entry as each file is converted. Once empty, the per-file-ignores table is removed and the codebase is print-free by construction.
- **Add a small "page version" probe** that diffs scraped DOM signals against a recorded baseline once a day. The freshness audit (decision #11) already detects status/price drift via HTTP; extending it to flag PAGE_MODEL schema changes would catch a Rightmove DOM rename before it triggers a wave of false-positive notifications.
- **Bot-resilience layer**: when a detail-page scrape returns less data than the scraper saw an hour ago, treat as a transient failure with backoff instead of writing a snapshot. Easier to add now that `has_property_details()` is the single gate.
- **Proactive cross-town merge audit**. The single-canonical-row fallback in `get_or_create_address` was guarded after the Lincoln Road incident (decision in *Lessons learned*), but historical merges from before the guard still surface one at a time as users notice ("this Reading property shows a Stevenage address"). A weekly job that fetches a sample URL per multi-property `address_id` and compares the rendered address to the stored `display_address` would find them all in one pass.
- **Self-host the e2e nightly** against a tiny fixture page rather than the live site, so CI doesn't depend on Rightmove's uptime.

---

## License

MIT. See [LICENSE.md](LICENSE.md).
