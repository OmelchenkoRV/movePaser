"""Consolidate 'removed' and 'OFF THE MARKET' statuses

Revision ID: 007
Revises: 006
Create Date: 2026-06-23

The statuses table accumulated two near-synonyms:

  id=4  'removed'         (set by _handle_removed_property since 2026-02)
  id=5  'OFF THE MARKET'  (set by the legacy OFF THE MARKET detector,
                           removed from the parser in commit 94ffbca)

`OFF THE MARKET` is the broader umbrella - it covers withdrawn,
re-listing, and any other "not actively for sale" state. The narrower
'removed' is collapsed into it: properties that pointed at id=5 get
re-pointed at id=4, then id=4 is renamed to OFF THE MARKET and id=5
deleted.

Application-side, every literal 'removed' / 'REMOVED' string is also
being updated to 'OFF THE MARKET' (separate commit). After both land,
the only canonical name in DB and code is OFF THE MARKET.

Idempotent: each step is no-op if already applied.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '007'
down_revision = '006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Resolve the two row ids by name rather than hardcoding 4 / 5.
    # Lookups in the `statuses` table get a fresh SERIAL id in CI / fresh
    # databases, so the literal ids in this comment are production-only.
    removed_id = conn.execute(text(
        "SELECT id FROM statuses WHERE name = 'removed'"
    )).scalar()
    off_market_id = conn.execute(text(
        "SELECT id FROM statuses WHERE name = 'OFF THE MARKET'"
    )).scalar()

    if removed_id is None and off_market_id is None:
        print("[007] Neither 'removed' nor 'OFF THE MARKET' present - skipping")
        return

    # CASE A: only 'OFF THE MARKET' exists - rename it to itself = no-op.
    if removed_id is None:
        print("[007] No 'removed' row found - nothing to consolidate")
        return

    # CASE B: only 'removed' exists - just rename. No properties to redirect.
    if off_market_id is None:
        result = conn.execute(text(
            "UPDATE statuses SET name = 'OFF THE MARKET' WHERE id = :rid"
        ), {"rid": removed_id})
        print(f"[007] Renamed 'removed' (id={removed_id}) to 'OFF THE MARKET' "
              f"({result.rowcount} row)")
        return

    # CASE C: both exist - merge. Order matters:
    #   1. redirect properties from the doomed row, so the DELETE that
    #      follows isn't blocked by the FK from properties.status_id
    #      (which has no ON DELETE clause - default NO ACTION refuses).
    #   2. DELETE the obsolete row to free up the 'OFF THE MARKET' name,
    #      because statuses.name is UNIQUE (statuses_name_key) and the
    #      rename in step 3 would otherwise conflict.
    #   3. rename the surviving row.
    #
    # Earlier draft did steps 1 -> 3 -> 2, which crashed on the
    # rename's UniqueViolationError because step 2 hadn't freed the name.
    redirected = conn.execute(text("""
        UPDATE properties SET status_id = :keep WHERE status_id = :drop
    """), {"keep": removed_id, "drop": off_market_id})
    print(f"[007] Redirected {redirected.rowcount} properties from "
          f"status_id={off_market_id} ('OFF THE MARKET') to "
          f"status_id={removed_id} ('removed')")

    # Delete the now-unused row (frees the 'OFF THE MARKET' name).
    conn.execute(text(
        "DELETE FROM statuses WHERE id = :drop"
    ), {"drop": off_market_id})
    print(f"[007] Deleted obsolete status id={off_market_id}")

    # Rename the surviving row.
    conn.execute(text(
        "UPDATE statuses SET name = 'OFF THE MARKET' WHERE id = :rid"
    ), {"rid": removed_id})
    print(f"[007] Renamed status id={removed_id} to 'OFF THE MARKET'")


def downgrade() -> None:
    """Best-effort reversal: rename 'OFF THE MARKET' back to 'removed' and
    recreate the legacy 'OFF THE MARKET' row. Cannot reconstruct which
    snapshots originally pointed at id=5 because the redirect is lossy."""
    conn = op.get_bind()

    target = conn.execute(text(
        "SELECT id FROM statuses WHERE name = 'OFF THE MARKET'"
    )).scalar()

    if target is None:
        print("[007] 'OFF THE MARKET' row not present; nothing to downgrade")
        return

    conn.execute(text(
        "UPDATE statuses SET name = 'removed' WHERE id = :id"
    ), {"id": target})

    conn.execute(text("""
        INSERT INTO statuses (name)
        VALUES ('OFF THE MARKET')
        ON CONFLICT (name) DO NOTHING
    """))
    print("[007] Renamed back to 'removed' and re-inserted legacy row")
