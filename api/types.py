"""
The listing ID as the API accepts it: digits only (FR-10.3).

[0-9] rather than \\d, which would also accept other scripts' digits such
as Arabic-Indic ones. The CLI also takes a Rightmove URL and finds the ID
in it; the API takes the ID alone.
"""
from typing import Annotated

from fastapi import Path
from pydantic import StringConstraints

LISTING_ID_PATTERN = r"^[0-9]{1,12}$"

# A listing ID in a route's path: /api/watchlist/{listing_id}
ListingIdPath = Annotated[str, Path(pattern=LISTING_ID_PATTERN, description="Rightmove listing ID, digits only")]

# A listing ID in a request body.
ListingId = Annotated[str, StringConstraints(pattern=LISTING_ID_PATTERN)]
