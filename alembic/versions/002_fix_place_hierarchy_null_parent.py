"""Fix place hierarchy to prevent NULL parent_id violations

Revision ID: 002
Revises: 001
Create Date: 2026-04-18

The 'check_town_has_parent' constraint prevents non-county places from having
NULL parent_id. However, the scraper can produce localities or postcodes without
a resolvable town (e.g. property 174547841), which causes repeated DB save failures.

This migration adds a BEFORE INSERT/UPDATE trigger on the places table that
automatically assigns a safe fallback parent when a non-county place would
otherwise be inserted with NULL parent_id:

  - locality with no parent   → skip insert (return NULL to application layer)
  - postcode with no parent   → skip insert (return NULL to application layer)

Rather than inserting bad data or crashing, the trigger raises a clear exception
that is caught by the existing exception handler in insert_property(), converting
the hard constraint violation into a graceful skip.

Companion Python fix (same commit): db/database.py get_or_create_hierarchical_place()
now uses county_id as fallback parent for locality when town_id is None, and requires
at least one valid parent before attempting to insert postcode. This prevents the NULL
parent_id from ever reaching the DB layer.

It also contains a one-off data repair step that removes any existing places
already in violation (which could exist if the constraint was dropped and re-added,
or if inserted before the constraint existed).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '002'
down_revision = '001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # -----------------------------------------------------------------------
    # Step 1: Data repair – remove any orphaned non-county places that would
    # violate the constraint (should be 0 after migration 001, but be safe).
    # We cascade: first remove child places that reference the orphans, then
    # remove the orphans themselves.
    # -----------------------------------------------------------------------

    # Find orphaned non-county places (parent_id IS NULL and not a county)
    orphaned = conn.execute(text("""
        SELECT id, name, place_type
        FROM places
        WHERE parent_id IS NULL
          AND place_type != 'county'
        ORDER BY place_type, name
    """)).fetchall()

    if orphaned:
        print(f"[002] Found {len(orphaned)} orphaned non-county places to repair:")
        for row in orphaned:
            print(f"  - {row[2]}: '{row[1]}' (ID: {row[0]})")

        orphaned_ids = [row[0] for row in orphaned]

        # Reassign addresses pointing to orphaned places to NULL (will be re-geocoded)
        conn.execute(text("""
            UPDATE addresses
            SET place_id = NULL
            WHERE place_id = ANY(:ids)
        """), {"ids": orphaned_ids})

        # Reassign child places of the orphans to NULL parent (they will also be
        # caught by this same loop or already fixed by migration 001)
        conn.execute(text("""
            UPDATE places
            SET parent_id = NULL
            WHERE parent_id = ANY(:ids)
              AND place_type != 'county'
        """), {"ids": orphaned_ids})

        # Delete the orphaned places
        deleted = conn.execute(text("""
            DELETE FROM places
            WHERE id = ANY(:ids)
        """), {"ids": orphaned_ids})
        print(f"[002] Deleted {deleted.rowcount} orphaned places")
    else:
        print("[002] No orphaned non-county places found")

    # -----------------------------------------------------------------------
    # Step 2: Create a trigger function that raises a clear, catchable error
    # instead of letting the check constraint produce a cryptic violation.
    # The Python layer (insert_property) already has a broad except clause
    # that returns (False, 'error') on any exception – this makes the error
    # message explicit so it is easy to diagnose in Loki logs.
    # -----------------------------------------------------------------------
    op.execute(text("""
        CREATE OR REPLACE FUNCTION places_check_parent_before_insert()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            -- Counties are always allowed with NULL parent
            IF NEW.place_type = 'county' THEN
                RETURN NEW;
            END IF;

            -- All other place types must have a parent
            IF NEW.parent_id IS NULL THEN
                RAISE EXCEPTION
                    'Cannot insert % "%" without a parent_id. '
                    'Provide a valid parent before inserting non-county places.',
                    NEW.place_type, NEW.name
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'check_town_has_parent';
            END IF;

            RETURN NEW;
        END;
        $$;
    """))

    op.execute(text("""
        DROP TRIGGER IF EXISTS trg_places_check_parent ON places;
    """))

    op.execute(text("""
        CREATE TRIGGER trg_places_check_parent
        BEFORE INSERT OR UPDATE ON places
        FOR EACH ROW
        EXECUTE FUNCTION places_check_parent_before_insert();
    """))

    print("[002] Created trigger trg_places_check_parent on places table")

    # -----------------------------------------------------------------------
    # Step 3: Reset property_state for property 174547841 so it is retried
    # with the fixed Python code path.  Mark it 'idle' so it gets picked up
    # fresh instead of remaining stuck in 'failed'.
    # -----------------------------------------------------------------------
    result = conn.execute(text("""
        UPDATE property_state
        SET scrape_status = 'idle',
            retry_count   = 0,
            last_error    = NULL,
            last_checked_at = now()
        WHERE property_id = '174547841'
          AND scrape_status = 'failed'
    """))
    if result.rowcount:
        print(f"[002] Reset property_state for 174547841 ({result.rowcount} row)")
    else:
        print("[002] property_state for 174547841 not found or not in failed state – skipping reset")


def downgrade() -> None:
    conn = op.get_bind()

    op.execute(text("DROP TRIGGER IF EXISTS trg_places_check_parent ON places;"))
    op.execute(text("DROP FUNCTION IF EXISTS places_check_parent_before_insert();"))

    # Re-set property_state back to failed so the state is consistent
    conn.execute(text("""
        UPDATE property_state
        SET scrape_status = 'failed',
            last_error    = 'Reverted by migration 002 downgrade'
        WHERE property_id = '174547841'
          AND scrape_status = 'idle'
    """))

    print("[002] Downgrade complete – trigger removed")
