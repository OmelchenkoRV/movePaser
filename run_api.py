"""
Management API - entry point (phase 9, FR-10.1).

Serves api.app with uvicorn. In production it runs in its own container
from the worker's image (`api` in docker-compose.prod.yml), and Caddy
sends https://<NTFY_DOMAIN>/api/* to it over the Docker network; the
container publishes no port.

Usage:
    API_TOKEN=... python run_api.py          # http://127.0.0.1:8000/api/health

Environment:
    API_TOKEN   the bearer token every route but /api/health needs
    API_HOST    the address to listen on (default 127.0.0.1; the container sets 0.0.0.0)
    API_PORT    default 8000
    API_DOCS    true to serve /api/docs and /api/openapi.json

uvicorn's own logging config is turned off, so its lines go through
setup_logging() and reach Loki as JSON like the worker's. Its access log
is off: the write log in api/audit.py records what FR-10.3 asks for.

The client address of each request comes from X-Forwarded-For, which
Caddy sets. Any address may send that header, because only containers on
the Docker network can reach the API at all.
"""
import os

import uvicorn

from api.app import create_app
from utils.logging_config import setup_logging


def main() -> None:
    setup_logging()
    uvicorn.run(
        create_app(),
        host=os.getenv("API_HOST", "127.0.0.1"),
        port=int(os.getenv("API_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_config=None,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
