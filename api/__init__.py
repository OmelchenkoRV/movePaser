"""
Management API (phase 9, FR-10.1 and FR-10.3).

A small FastAPI app, run as one more process from the worker's image, in
its own container (`api` in docker-compose.prod.yml, started by
run_api.py). It calls the same repositories as the CLIs, so no rule is
written twice. It is reached only over HTTPS, through the Caddy reverse
proxy that serves ntfy, under /api.

    settings.py   API_TOKEN and the other settings, read from the environment
    security.py   the bearer token check and the rate limit
    audit.py      the log of every write
    types.py      the listing ID type: digits only
    watchlist.py  the watchlist routes (FR-10.2)
    search_areas.py  the search area routes (FR-10.8)
    app_settings.py  the settings routes (FR-10.6)
    schemas.py    the request and response bodies: the contract
    app.py        create_app(): the app, its database pool and /api/health
"""
