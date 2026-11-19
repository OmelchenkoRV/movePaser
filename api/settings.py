"""
Settings of the management API, read from the environment.

API_TOKEN is the bearer token every route but /api/health needs
(FR-10.3). It is a secret, so it stays in the environment (FR-10.5) and is
never logged. A token shorter than MIN_TOKEN_LENGTH counts as unset: the
API then answers every route but the health check with 503, rather than
accepting a weak token.

API_DOCS=true publishes the OpenAPI schema and the interactive docs at
/api/openapi.json and /api/docs. They are off by default: they need no
token and would list every route to anyone.
"""
import logging
import os
from dataclasses import dataclass
from typing import Mapping, Optional

logger = logging.getLogger(__name__)

# FR-10.3: requests are limited to 30 a minute, for each client address.
RATE_LIMIT = 30
RATE_WINDOW_SECONDS = 60

# `openssl rand -hex 32` gives 64 characters.
MIN_TOKEN_LENGTH = 32

_TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ApiSettings:
    token: Optional[str] = None
    docs: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "ApiSettings":
        token = (env.get("API_TOKEN") or "").strip() or None
        if token is not None and len(token) < MIN_TOKEN_LENGTH:
            logger.error(
                "API_TOKEN is too short and is ignored",
                extra={"min_length": MIN_TOKEN_LENGTH},
            )
            token = None
        return cls(token=token, docs=(env.get("API_DOCS") or "").strip().lower() in _TRUE)

    def __repr__(self) -> str:
        # Keeps the token out of tracebacks and debug output.
        return f"ApiSettings(token={'set' if self.token else 'unset'}, docs={self.docs})"
