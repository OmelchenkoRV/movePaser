"""Add check constraint to ensure only counties can have NULL parent_id

Revision ID: 001
Revises:
Create Date: 2026-04-08 15:30:00.000000

This migration adds a check constraint to the places table to prevent
data integrity issues where non-county places end up with NULL parent_id.

Only counties (top-level geographic entities) should have NULL parent_id.
All other place types (town, locality, postcode) must have a parent.

This migration also includes a data migration step to fix any existing
orphaned places before adding the constraint.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add check constraint for parent_id.

    Steps:
    1. Fix orphaned towns by merging duplicates
    2. Fix orphaned postcodes by linking to correct towns
    3. Add check constraint to prevent future issues

    This constraint ensures that:
    - Counties can have NULL parent_id (they are top-level)
    - All other place types (town, locality, postcode) must have a parent_id

    The constraint is named 'check_town_has_parent' for historical reasons,
    but it actually applies to all non-county place types.
    """
    conn = op.get_bind()

    # Step 1: Find and merge duplicate towns
    # For each orphaned town (parent_id IS NULL), check if a correct version exists
    duplicate_towns = conn.execute(text("""
        SELECT
            orphaned.id as orphaned_id,
            orphaned.name as town_name,
            correct.id as correct_id
        FROM places orphaned
        INNER JOIN places correct ON orphaned.name = correct.name
            AND orphaned.place_type = correct.place_type
            AND correct.place_type = 'town'
            AND orphaned.parent_id IS NULL
            AND correct.parent_id IS NOT NULL
        WHERE orphaned.place_type = 'town'
    """)).fetchall()

    for row in duplicate_towns:
        orphaned_id = row[0]
        town_name = row[1]
        correct_id = row[2]

        print(f"Merging orphaned town '{town_name}' (ID: {orphaned_id}) into correct town (ID: {correct_id})")

        # Move all child places (localities, postcodes) from orphaned to correct town
        conn.execute(text("""
            UPDATE places SET parent_id = :correct_id WHERE parent_id = :orphaned_id
        """), {"correct_id": correct_id, "orphaned_id": orphaned_id})

        # Move all addresses directly linked to orphaned town
        conn.execute(text("""
            UPDATE addresses SET place_id = :correct_id WHERE place_id = :orphaned_id
        """), {"correct_id": correct_id, "orphaned_id": orphaned_id})

        # Delete the orphaned town
        conn.execute(text("""
            DELETE FROM places WHERE id = :orphaned_id
        """), {"orphaned_id": orphaned_id})

    # Step 2: Fix orphaned postcodes
    # Link postcodes with NULL parent_id to their appropriate towns based on postcode prefix

    # Mapping of postcode prefixes to town names
    postcode_to_town = [
        ('RG', 'Reading'),    # Reading postcodes
        ('SG', 'Stevenage'),  # Stevenage postcodes
        ('GU', 'Guildford'),  # Guildford postcodes
        ('KT', 'Epsom and Ewell'),  # Epsom postcodes
        ('CM', 'Chelmsford'), # Chelmsford postcodes
    ]

    for prefix, town_name in postcode_to_town:
        # Get the correct town ID
        town_row = conn.execute(text("""
            SELECT id FROM places
            WHERE name = :town_name AND place_type = 'town' AND parent_id IS NOT NULL
            LIMIT 1
        """), {"town_name": town_name}).fetchone()

        if town_row:
            town_id = town_row[0]
            # Update orphaned postcodes with this prefix
            result = conn.execute(text("""
                UPDATE places
                SET parent_id = :town_id
                WHERE place_type = 'postcode'
                  AND parent_id IS NULL
                  AND name LIKE :pattern
            """), {"town_id": town_id, "pattern": f"{prefix}%"})

            if result.rowcount > 0:
                print(f"Fixed {result.rowcount} orphaned {prefix} postcodes -> {town_name} (ID: {town_id})")

    # Step 3: Delete Test County if it exists
    conn.execute(text("""
        DELETE FROM places WHERE name = 'Test County' AND place_type = 'county'
    """))

    # Step 4: Check if any orphaned places still exist (should be 0)
    remaining = conn.execute(text("""
        SELECT COUNT(*) FROM places
        WHERE parent_id IS NULL AND place_type != 'county'
    """)).scalar()

    if remaining > 0:
        print(f"WARNING: {remaining} orphaned places still exist after data migration")
        # List them for debugging
        orphaned = conn.execute(text("""
            SELECT id, name, place_type FROM places
            WHERE parent_id IS NULL AND place_type != 'county'
        """)).fetchall()
        for place in orphaned:
            print(f"  - {place[2]}: {place[1]} (ID: {place[0]})")
    else:
        print("✓ All orphaned places fixed successfully")

    # Step 5: Now add the check constraint (data is clean)
    op.create_check_constraint(
        'check_town_has_parent',
        'places',
        "place_type = 'county' OR (place_type != 'county' AND parent_id IS NOT NULL)"
    )


def downgrade() -> None:
    """Remove the parent_id check constraint.

    This allows places of any type to have NULL parent_id again.
    Only use this if you need to revert to the old schema.
    """
    op.drop_constraint('check_town_has_parent', 'places', type_='check')
