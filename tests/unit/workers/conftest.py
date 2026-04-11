"""
Unit test fixtures for the workers package.

Problem solved here
-------------------
Two modules in the workers package perform I/O or raise at *import time*,
which breaks unit tests that run without local infrastructure:

1. workers/minio_config.py
   Raises ValueError at module level if MINIO_ACCESS_KEY / MINIO_SECRET_KEY
   env vars are absent.  workers/image_tasks.py imports minio_config at the
   top of the file, so the raise fires the moment pytest collects any test
   that touches image_tasks — before any patch() context manager can run.

2. workers/geocoding/geocoding.py
   Calls asyncpg.connect(**DB_CONFIG) inside the async functions, but when
   pytest collects the full suite the module may have been imported by an
   earlier test file in a state where asyncpg is not yet patched, causing
   real connection attempts to 127.0.0.1:5432.

Fix
---
Use sys.modules injection + autouse session-scoped fixtures to install stubs
before any test module in this directory is imported.  This is the standard
pytest pattern for modules that have side-effectful top-level code.
"""
import sys
import types
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# Stub workers.minio_config before image_tasks is imported
#
# Injecting a fake module into sys.modules means that when image_tasks does
#   from workers.minio_config import get_minio_client, ...
# it gets our stub instead of executing minio_config.py (and hitting the raise).
# ---------------------------------------------------------------------------

def _make_minio_config_stub():
    mod = types.ModuleType("workers.minio_config")
    mod.MINIO_BUCKET = "test-bucket"
    mod.MINIO_ENDPOINT = "localhost:9000"
    mod.MINIO_ACCESS_KEY = "test-key"
    mod.MINIO_SECRET_KEY = "test-secret"
    mod.MINIO_SECURE = False
    mod.get_minio_client = MagicMock(return_value=MagicMock())
    mod.ensure_bucket_exists = MagicMock()
    mod.get_object_url = MagicMock(return_value="http://localhost:9000/test-bucket/obj")
    return mod


# Install the stub immediately at module load time (conftest.py is loaded
# before any test file in this directory is collected).
if "workers.minio_config" not in sys.modules:
    sys.modules["workers.minio_config"] = _make_minio_config_stub()


# ---------------------------------------------------------------------------
# Session-scoped fixture: patch asyncpg.connect for all unit worker tests
#
# geocoding_handler calls workers.geocoding.geocoding.reverse_geocode_missing_postcodes
# which opens a real asyncpg connection.  Individual tests patch GeocodingService
# at the method level, but asyncpg.connect is called before that in the function
# body.  This session fixture patches it globally for the workers unit suite so
# that even if a test's own patch is applied too late, no real connection fires.
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True, scope="package")
def _stub_asyncpg_for_worker_units():
    """
    Patch asyncpg.connect for the workers unit test package only.

    scope="package" limits the patch to tests collected from this directory
    (tests/unit/workers/), so it does not leak into integration or e2e tests
    that need a real asyncpg connection.
    """
    mock_conn = AsyncMock()
    mock_conn.fetchval = AsyncMock(return_value=None)
    mock_conn.fetchrow = AsyncMock(return_value=None)
    mock_conn.fetch = AsyncMock(return_value=[])
    mock_conn.execute = AsyncMock(return_value="UPDATE 0")
    mock_conn.close = AsyncMock()

    with patch("asyncpg.connect", new_callable=AsyncMock, return_value=mock_conn):
        yield mock_conn
