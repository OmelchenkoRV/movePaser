"""
Add UNIQUE constraint for postcode places

UK postcodes are globally unique, so we add a partial unique index:
UNIQUE(name, place_type) WHERE place_type = 'postcode'

This prevents duplicate postcode places from being created.
"""
import asyncio
import asyncpg
from db.config import DB_CONFIG


async def main():
    print('=' * 80)
    print('ADD POSTCODE UNIQUE CONSTRAINT')
    print('=' * 80)

    conn = await asyncpg.connect(**DB_CONFIG)

    # Check if constraint already exists
    existing = await conn.fetchval("""
        SELECT COUNT(*)
        FROM pg_indexes
        WHERE tablename = 'places'
          AND indexname = 'places_postcode_unique'
    """)

    if existing > 0:
        print('\n[INFO] Constraint already exists: places_postcode_unique')
        print('[SKIP] No action needed')
        await conn.close()
        return

    # Check for existing duplicates
    duplicates_count = await conn.fetchval("""
        SELECT COUNT(*)
        FROM (
            SELECT name
            FROM places
            WHERE place_type = 'postcode'
            GROUP BY name
            HAVING COUNT(*) > 1
        ) sub
    """)

    if duplicates_count > 0:
        print(f'\n[ERROR] Found {duplicates_count} duplicate postcodes!')
        print('Cannot add UNIQUE constraint with duplicates present.')
        print('\nPlease run first:')
        print('  python merge_duplicate_postcode_places.py')
        print('\nThen retry this script.')
        await conn.close()
        return

    print('\n[INFO] No duplicate postcodes found')
    print('[INFO] Safe to add UNIQUE constraint')

    # Create partial unique index
    print('\nCreating UNIQUE constraint...')

    await conn.execute("""
        CREATE UNIQUE INDEX places_postcode_unique
        ON places (name, place_type)
        WHERE place_type = 'postcode'
    """)

    print('[SUCCESS] Created index: places_postcode_unique')
    print('  Constraint: UNIQUE(name, place_type) WHERE place_type = postcode')

    # Also add unique constraint for other place types (name, place_type, parent_id)
    # This prevents duplicates like "Reading, town, parent=Berkshire" appearing twice

    existing_composite = await conn.fetchval("""
        SELECT COUNT(*)
        FROM pg_indexes
        WHERE tablename = 'places'
          AND indexname = 'places_composite_unique'
    """)

    if existing_composite == 0:
        print('\nCreating composite UNIQUE constraint for other place types...')

        # Check for duplicates first
        other_duplicates = await conn.fetchval("""
            SELECT COUNT(*)
            FROM (
                SELECT name, place_type, parent_id
                FROM places
                WHERE place_type != 'postcode'
                GROUP BY name, place_type, parent_id
                HAVING COUNT(*) > 1
            ) sub
        """)

        if other_duplicates > 0:
            print(f'[WARNING] Found {other_duplicates} duplicate non-postcode places')
            print('Skipping composite unique constraint')
        else:
            await conn.execute("""
                CREATE UNIQUE INDEX places_composite_unique
                ON places (name, place_type, COALESCE(parent_id, -1))
            """)
            print('[SUCCESS] Created index: places_composite_unique')
            print('  Constraint: UNIQUE(name, place_type, parent_id)')
    else:
        print('[INFO] Composite constraint already exists: places_composite_unique')

    # Verify constraints
    print('\n' + '=' * 80)
    print('VERIFICATION')
    print('=' * 80)

    indexes = await conn.fetch("""
        SELECT indexname, indexdef
        FROM pg_indexes
        WHERE tablename = 'places'
          AND indexname LIKE '%unique%'
        ORDER BY indexname
    """)

    print('\nUnique constraints on places table:')
    for idx in indexes:
        print(f'  - {idx["indexname"]}')
        print(f'    {idx["indexdef"]}')

    print('\n' + '=' * 80)
    print('[SUCCESS] UNIQUE constraints applied!')
    print('=' * 80)
    print('\nBenefits:')
    print('  1. Prevents duplicate postcode places from being created')
    print('  2. Ensures data consistency')
    print('  3. Prevents future geocoding errors due to duplicates')
    print('  4. Database enforces uniqueness at INSERT time')
    print('\n' + '=' * 80)

    await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
