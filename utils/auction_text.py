"""
Whether a description says the house is sold by auction (FR-3.10).

Rightmove's own flag (scraper/extractors/auction.py) is set by how the
agent lists the house, and some auction lots are listed as private sales:
on 31 December 2026 four of the 40 houses valued furthest above their
asking prices were lots with the flag off, their "asking price" an
auction guide. Their descriptions say so: "Sale by Modern Auction",
"Being Sold by Purplebricks Modern Auction", "offered through Modern
Method of Auction", "For Sale by Auction on the 21st December", "Lot 147
for sale".

Only a sale to come counts, not one of the past ("was sold at auction in
2019"), nor a word such as an auctioneer's name. Alembic 068 holds the
same pattern for the snapshots stored before.
"""
import re
from typing import Optional

PATTERN = (r"\b(?:for sale|(?<!was )(?<!been )(?<!were )(?<!previously )(?<!recently )sold|sale|offered|"
           r"marketed|available|selling) (?:by|via|through|at|in) (?:an? |the |our )?(?:[a-z0-9'-]+ ){0,4}auction\b"
           r"|\blot [0-9]+[a-z]? for sale\b"
           r"|\bundisclosed reserve price\b"
           r"|\bauctioneer'?s comments\b")
_AUCTION = re.compile(PATTERN)
# Headings run into the text after them: "Modern AuctionThis property".
_RUN_ON = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def says_auction(description: Optional[str]) -> bool:
    """True when the description says the house is for sale by auction."""
    if not description:
        return False
    return bool(_AUCTION.search(" ".join(_RUN_ON.sub(" ", description).lower().replace("\u2019", "'").split())))
