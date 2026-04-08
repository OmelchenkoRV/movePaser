"""Check parent_id nulls in places table"""
import asyncio
import asyncpg
from db.config import DB_CONFIG


async def check_parent_id_nulls():
    """Check which place types have null parent_id values"""
    print(f"Connecting to database:")
    print(f"  Host: {DB_CONFIG['host']}")
    print(f"  Port: {DB_CONFIG['port']}")
    print(f"  Database: {DB_CONFIG['database']}")
    print(f"  User: {DB_CONFIG['user']}")

    conn = await asyncpg.connect(
        host=DB_CONFIG['host'],
        port=DB_CONFIG['port'],
        database=DB_CONFIG['database'],
        user=DB_CONFIG['user'],
        password=DB_CONFIG['password']
    )
    print("Connected successfully!\n")

    try:
        # Count nulls by place_type
        print("\n=== Parent ID Nulls by Place Type ===")
        results = await conn.fetch("""
            SELECT
                place_type,
                COUNT(*) as total_count,
                COUNT(parent_id) as with_parent,
                COUNT(*) - COUNT(parent_id) as null_parents
            FROM places
            GROUP BY place_type
            ORDER BY place_type
        """)

        for row in results:
            print(f"\n{row['place_type'].upper()}:")
            print(f"  Total: {row['total_count']}")
            print(f"  With parent: {row['with_parent']}")
            print(f"  NULL parents: {row['null_parents']}")

        # Show some examples of each type with null parent_id
        print("\n\n=== Examples of NULL parent_id (by type) ===")
        for place_type in ['county', 'town', 'locality', 'postcode']:
            examples = await conn.fetch("""
                SELECT id, name, place_type, parent_id
                FROM places
                WHERE place_type = $1 AND parent_id IS NULL
                LIMIT 5
            """, place_type)

            if examples:
                print(f"\n{place_type.upper()} (showing up to 5):")
                for ex in examples:
                    print(f"  ID: {ex['id']}, Name: {ex['name']}")

        # Check if there are any non-county places with NULL parent_id (potential issues)
        print("\n\n=== Potential Issues (non-county with NULL parent) ===")
        issues = await conn.fetch("""
            SELECT place_type, COUNT(*) as count
            FROM places
            WHERE parent_id IS NULL AND place_type != 'county'
            GROUP BY place_type
        """)

        if issues:
            for issue in issues:
                print(f"WARNING: {issue['place_type']}: {issue['count']} records with NULL parent_id")
        else:
            print("OK: No issues found - only counties have NULL parent_id")

        # Get detailed info about problematic towns
        print("\n\n=== Detailed Analysis of Towns with NULL parent ===")
        town_details = await conn.fetch("""
            SELECT t.id, t.name, t.created_at,
                   COUNT(DISTINCT p.id) as postcode_count,
                   COUNT(DISTINCT l.id) as locality_count
            FROM places t
            LEFT JOIN places l ON l.parent_id = t.id AND l.place_type = 'locality'
            LEFT JOIN places p ON p.parent_id = t.id AND p.place_type = 'postcode'
            WHERE t.place_type = 'town' AND t.parent_id IS NULL
            GROUP BY t.id, t.name, t.created_at
            ORDER BY t.created_at
        """)

        for town in town_details:
            print(f"\nTown: {town['name']} (ID: {town['id']})")
            print(f"  Created: {town['created_at']}")
            print(f"  Has {town['locality_count']} localities")
            print(f"  Has {town['postcode_count']} postcodes")

            # Check if this town has addresses
            addr_count = await conn.fetchval("""
                WITH RECURSIVE town_tree AS (
                    SELECT id FROM places WHERE id = $1
                    UNION
                    SELECT p.id FROM places p
                    INNER JOIN town_tree tt ON p.parent_id = tt.id
                )
                SELECT COUNT(*) FROM addresses a
                INNER JOIN town_tree tt ON a.place_id = tt.id
            """, town['id'])
            print(f"  Used by {addr_count} addresses (directly or via children)")

    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(check_parent_id_nulls())
