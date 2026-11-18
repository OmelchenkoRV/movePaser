"""
Repository layer for the scraper database (REFACTORING_PLAN.md C1).

Follows the shape validated in workers/geocoding/: each repository owns
one table family and takes the asyncpg pool in its constructor.
DatabaseConnector (db/database.py) remains the facade that call sites
import; it delegates here.

The places repository predates this package - it lives in db/places.py
(PlaceRepository) because it is shared with the geocoding worker.
"""
from db.repositories.addresses import AddressRepository
from db.repositories.agents import AgentRepository
from db.repositories.dwellings import DwellingRepository
from db.repositories.listings import ListingRepository
from db.repositories.lookups import LookupRepository
from db.repositories.snapshots import SnapshotRepository
from db.repositories.watchlist import WatchlistRepository

__all__ = [
    "AddressRepository",
    "AgentRepository",
    "DwellingRepository",
    "ListingRepository",
    "LookupRepository",
    "SnapshotRepository",
    "WatchlistRepository",
]
