"""Mark the auction lots their agents list as private sales

Revision ID: 068
Revises: 067
Create Date: 2027-01-01

FR-3.10: listing_snapshots.is_auction is Rightmove's own flag (Alembic
029), false for some lots whose description says "Sale by Modern Auction"
or "For Sale by Auction on the 21st December". The scraper now reads the
description too (utils/auction_text.py); this marks the snapshots stored
before, so that no listing looks as if it had changed to an auction at its
next scrape, and the offers leave the lots out from today.

Downgrade changes nothing: which snapshots had the flag off is not kept.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '068'
down_revision = '067'
branch_labels = None
depends_on = None

# utils/auction_text.py's PATTERN as of this revision, a word's edge as \y.
PATTERN = (
    r"\y(?:for sale|(?<!was )(?<!been )(?<!were )(?<!previously )(?<!recently )sold|sale|offered|mark"
    r"eted|available|selling) (?:by|via|through|at|in) (?:an? |the |our )?(?:[a-z0-9'-]+ ){0,4}auctio"
    r"n\y|\ylot [0-9]+[a-z]? for sale\y|\yundisclosed reserve price\y|\yauctioneer'?s comments\y"
)


# The description as says_auction reads it.
MARK = r"""
    UPDATE listing_snapshots
       SET is_auction = true
     WHERE is_auction IS NOT TRUE
       AND description ILIKE ANY (ARRAY['%auction%', '%lot %', '%reserve price%'])
       AND regexp_replace(lower(replace(regexp_replace(description, '([a-z0-9])([A-Z])', '\1 \2', 'g'),
                                        chr(8217), chr(39))), '\s+', ' ', 'g') ~ :pattern
"""


def upgrade() -> None:
    marked = op.get_bind().execute(text(MARK), {"pattern": PATTERN}).rowcount
    print(f"[068] {marked} snapshots of auction lots marked")


def downgrade() -> None:
    pass
