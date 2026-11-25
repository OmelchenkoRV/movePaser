"""
Property snapshot storage and reads.

Owns the append-only `listing_snapshots` table: change detection
against the latest snapshot (`v_listing_latest`, Alembic 014), the raw
snapshot INSERT, coordinate backfill, and the read/stat queries. The
insert_property ORCHESTRATION (lookup resolution, place hierarchy,
address ladder) stays in DatabaseConnector - this repository only
touches the snapshot table itself.
"""
import logging
import uuid
from typing import Dict, Optional

import asyncpg

from utils.description_flags import DEFAULT_FLAGS, FlagPhrases

logger = logging.getLogger(__name__)


class SnapshotRepository:
    """Reads and writes for the properties snapshot table."""

    def __init__(self, pool: asyncpg.Pool, flags: FlagPhrases = DEFAULT_FLAGS):
        self.pool = pool
        self.flags = flags          # the run's flag phrases (FR-3.5, FR-10.4)

    async def get_latest_snapshot(self, listing_id: str) -> Optional[Dict]:
        """Get the most recent snapshot for a property.

        Returns lookup IDs (status_id, property_type_id, etc.) AND their
        resolved names (status, property_type, etc.) plus the joined
        address display string. The names are needed by
        `_handle_removed_property` to write an *inherited* removed
        snapshot via insert_property's name->ID resolution; the legacy
        has_changes() caller only consumes the IDs and ignores the new
        columns.
        """
        async with self.pool.acquire() as conn:
            # Pattern B: drive the row pick via v_listing_latest so
            # this site shares the single "latest snapshot per
            # property" contract with the other callers; the joins
            # still resolve lookup names because the view selects
            # every column of the underlying row.
            row = await conn.fetchrow("""
                SELECT
                    p.listing_id, p.price, p.status_id,
                    p.bedrooms, p.bathrooms,
                    p.property_type_id, p.description,
                    p.latitude, p.longitude,
                    p.offer_type_id, p.reduced_on, p.added_on,
                    p.size, p.council_tax_band, p.tenure_id,
                    p.address_id, p.is_auction,
                    a.display_address           AS full_address,
                    s.name                      AS status,
                    pt.name                     AS property_type,
                    ot.name                     AS offer_type,
                    tt.name                     AS tenure
                FROM v_listing_latest p
                LEFT JOIN addresses      a  ON a.id  = p.address_id
                LEFT JOIN statuses       s  ON s.id  = p.status_id
                LEFT JOIN property_types pt ON pt.id = p.property_type_id
                LEFT JOIN offer_types    ot ON ot.id = p.offer_type_id
                LEFT JOIN tenure_types   tt ON tt.id = p.tenure_id
                WHERE p.listing_id = $1
            """, listing_id)
            return dict(row) if row else None

    async def has_changes(self, listing_id: str, new_data: Dict) -> bool:
        """
        Check if the new data differs from the latest snapshot.

        Returns True if changed vs latest (should insert new snapshot).
        Returns False if identical to latest (skip insertion).

        Tracks changes in critical fields: price, offer_type_id, status_id,
        reduced_on, the set of flag phrases in the description
        (FR-3.5, utils/description_flags.py) and the auction flag
        (FR-3.8). Any other description edit is not a change.

        Note: Compares against the latest snapshot only, not all historical snapshots.
        This means a property that returns to a previous price/status will still
        generate a new snapshot and trigger a notification.
        """
        async with self.pool.acquire() as conn:
            # Pattern B: read from v_listing_latest (Alembic 014) so
            # this caller shares the single "latest snapshot per
            # property" contract with get_all_properties_latest,
            # backfill_coordinates, image_tasks.update_property_images_in_db,
            # and freshness_audit. The view encodes the DISTINCT ON / ORDER BY
            # shape once - we just SELECT.
            latest = await conn.fetchrow("""
                SELECT price, status_id, offer_type_id, reduced_on, description, is_auction
                FROM v_listing_latest
                WHERE listing_id = $1
            """, listing_id)

        if not latest:
            # No previous snapshot, this is a new property
            return True

        # offer_type_id stays null-safe: a null price qualifier cannot be told
        # apart from a failed extraction, so only a non-null change counts.
        new_offer_type_id = new_data.get('offer_type_id')
        offer_type_changed = (new_offer_type_id is not None
                              and new_offer_type_id != latest['offer_type_id'])

        # status_id: the parser reports whether badge extraction failed. When it
        # succeeded, a null status is a genuine "no badge" - so a transition both
        # to and from null (SOLD STC appearing or being removed) is a real change.
        new_status_id = new_data.get('status_id')
        if new_data.get('status_extraction_failed'):
            status_changed = False
        else:
            status_changed = new_status_id != latest['status_id']

        # FR-3.5: only the flag phrases count, and only when both
        # descriptions are known.
        description_flags_changed = self.flags.changed(latest['description'], new_data.get('description'))

        # FR-3.8: the auction flag counts only when both values are known.
        # Unknown on the stored side is a snapshot from before the flag was
        # read, which fill_auction_flag() completes without a new snapshot;
        # unknown on the new side is a page that did not say.
        new_is_auction, stored_is_auction = new_data.get('is_auction'), latest.get('is_auction')
        auction_changed = (new_is_auction is not None and stored_is_auction is not None
                           and new_is_auction != stored_is_auction)

        if (latest['price'] == new_data.get('price') and
                not offer_type_changed and
                not status_changed and
                not description_flags_changed and
                not auction_changed and
                latest['reduced_on'] == new_data.get('reduced_on')):
            # Debug: hot-path no-op, off at INFO so Loki isn't flooded
            # with one record per skipped property in every Phase 2 run.
            logger.debug(
                "No changes vs. latest snapshot",
                extra={"listing_id": listing_id},
            )
            return False

        # Build a single structured changes event so Loki/Grafana can
        # query "which properties moved price more than £20k this
        # week" without parsing four separate log lines per property.
        changes: dict = {}
        if latest['price'] != new_data.get('price'):
            changes["price"] = {"from": latest['price'], "to": new_data.get('price')}
        if offer_type_changed:
            changes["offer_type_id"] = {"from": latest['offer_type_id'], "to": new_offer_type_id}
        if status_changed:
            changes["status_id"] = {"from": latest['status_id'], "to": new_status_id}
        if description_flags_changed:
            changes["description_flags"] = {
                "from": sorted(self.flags.of(latest['description'])),
                "to": sorted(self.flags.of(new_data.get('description'))),
            }
        if auction_changed:
            changes["is_auction"] = {"from": stored_is_auction, "to": new_is_auction}
        if latest['reduced_on'] != new_data.get('reduced_on'):
            changes["reduced_on"] = {
                "from": str(latest['reduced_on']) if latest['reduced_on'] else None,
                "to": new_data.get('reduced_on'),
            }
        logger.info(
            "Property change detected vs. latest snapshot",
            extra={"listing_id": listing_id, "changes": changes},
        )

        return True

    async def backfill_coordinates(self, listing_id: str, coordinates: dict):
        """
        Update latitude/longitude on the latest snapshot if currently NULL.

        Called when has_changes() returns False (no snapshot inserted) but the
        freshly scraped data has coordinates that the stored snapshot is missing.
        This heals gaps caused by coordinate extraction outages without creating
        duplicate snapshots.

        Args:
            listing_id: Rightmove property ID
            coordinates: Dict with 'latitude' and 'longitude' keys
        """
        async with self.pool.acquire() as conn:
            # Pattern B: scope the candidate via v_listing_latest.
            # The view returns exactly one row per listing_id (the
            # latest snapshot); the AND latitude IS NULL filter then
            # only fires when that row actually needs the backfill -
            # same semantics as the previous inline DISTINCT ON.
            updated = await conn.fetchval("""
                UPDATE listing_snapshots
                SET latitude  = $1,
                    longitude = $2
                WHERE id = (
                    SELECT id FROM v_listing_latest
                    WHERE listing_id = $3
                      AND latitude IS NULL
                )
                RETURNING id
            """, coordinates["latitude"], coordinates["longitude"], listing_id)

        if updated:
            logger.info(
                "Backfilled coordinates on latest snapshot",
                extra={
                    "listing_id": listing_id,
                    "lat": coordinates["latitude"],
                    "lon": coordinates["longitude"],
                },
            )

    async def fill_auction_flag(self, listing_id: str, is_auction: bool) -> bool:
        """FR-3.8: write the auction flag into the latest snapshot when it
        has none yet, the way backfill_coordinates() completes missing
        coordinates. The first full scrape after the flag was added reads
        it for every listing, and this keeps that from writing a snapshot,
        and so a push, for each. Returns whether a row was filled."""
        async with self.pool.acquire() as conn:
            updated = await conn.fetchval("""
                UPDATE listing_snapshots
                SET is_auction = $1
                WHERE id = (
                    SELECT id FROM v_listing_latest
                    WHERE listing_id = $2
                      AND is_auction IS NULL
                )
                RETURNING id
            """, is_auction, listing_id)
        if updated:
            logger.debug(
                "Filled the auction flag on the latest snapshot",
                extra={"listing_id": listing_id, "is_auction": is_auction},
            )
        return updated is not None

    async def correct_size(self, listing_id: str, size: Optional[int]) -> bool:
        """FR-4.14: write the size a light check read from the listing's
        page into its latest snapshot, when it differs; None is a page
        with no size, or with an implausible one. The size is not a
        change that writes a snapshot, so this is how a size stored
        before it was read with its unit is put right. Returns whether
        the row changed."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                WITH latest AS (
                    SELECT id, size FROM v_listing_latest WHERE listing_id = $1
                )
                UPDATE listing_snapshots s
                SET size = $2::integer
                FROM latest
                WHERE s.id = latest.id
                  AND latest.size IS DISTINCT FROM $2::integer
                RETURNING latest.size AS old_size
            """, listing_id, size)
        if row is None:
            return False
        logger.info(
            "Corrected the size on the latest snapshot",
            extra={"listing_id": listing_id, "old_size_sqft": row["old_size"], "size_sqft": size},
        )
        return True

    async def insert_snapshot(
        self,
        data: Dict,
        *,
        offer_type_id: Optional[int],
        property_type_id: Optional[int],
        status_id: Optional[int],
        tenure_type_id: Optional[int],
        address_id: Optional[int],
    ) -> None:
        """Insert one raw snapshot row.

        The lookup/address IDs are resolved by the DatabaseConnector
        orchestrator before calling; this method only writes the row.
        """
        coordinates = data.get("coordinates", {})
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO listing_snapshots (
                    id, listing_id, offer_type_id, property_type_id, status_id,
                    address_id, price,
                    latitude, longitude,
                    bedrooms, bathrooms, description,
                    added_on, reduced_on, size, tenure_id, council_tax_band,
                    is_auction
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
                """,
                str(uuid.uuid4()),
                data.get("listing_id"),
                offer_type_id,
                property_type_id,
                status_id,
                address_id,
                data.get("price"),
                coordinates.get("latitude"),
                coordinates.get("longitude"),
                data.get("bedrooms"),
                data.get("bathrooms"),
                data.get("description"),
                data.get("added_on"),
                data.get("reduced_on"),
                data.get("size"),
                tenure_type_id,
                data.get("council_tax_band"),
                data.get("is_auction"),
            )

    async def get_property_latest(self, listing_id: str) -> Optional[Dict]:
        """Get the latest snapshot for a property by ID.

        Pattern B: reads from v_listing_latest (Alembic 014) so this
        caller shares the single "latest snapshot per property"
        contract with has_changes, backfill_coordinates, image_tasks
        update path, freshness_audit, and get_all_properties_latest.
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM v_listing_latest WHERE listing_id = $1",
                listing_id
            )
            return dict(row) if row else None

    async def get_property_history(self, listing_id: str) -> list:
        """Get all snapshots for a property (history)"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM listing_snapshots WHERE listing_id = $1 ORDER BY created_at DESC",
                listing_id
            )
            return [dict(row) for row in rows]

    async def get_all_properties_latest(self) -> list:
        """Get the latest snapshot for each unique property.

        Reads from the `v_listing_latest` view (Alembic 014) so the
        DISTINCT ON shape isn't duplicated across callers.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM v_listing_latest")
            return [dict(row) for row in rows]

    async def get_snapshot_count(self, listing_id: str) -> int:
        """Get the number of snapshots for a property"""
        async with self.pool.acquire() as conn:
            result = await conn.fetchval(
                "SELECT COUNT(*) FROM listing_snapshots WHERE listing_id = $1",
                listing_id
            )
            return result or 0

    async def get_stats(self) -> Dict:
        """Get database statistics"""
        async with self.pool.acquire() as conn:
            # Total snapshots
            total_snapshots = await conn.fetchval("SELECT COUNT(*) FROM listing_snapshots")

            # Unique properties
            unique_properties = await conn.fetchval(
                "SELECT COUNT(DISTINCT listing_id) FROM listing_snapshots"
            )

            # Average price from latest snapshots only.
            # Reads v_listing_latest (Alembic 014) so the per-property
            # DISTINCT ON isn't re-inlined.
            avg_price = await conn.fetchval("""
                SELECT AVG(price) FROM v_listing_latest WHERE price IS NOT NULL
            """)

            # Properties with price changes
            price_changes = await conn.fetchval("""
                SELECT COUNT(DISTINCT listing_id)
                FROM (
                    SELECT listing_id, COUNT(DISTINCT price) as price_count
                    FROM listing_snapshots
                    WHERE price IS NOT NULL
                    GROUP BY listing_id
                    HAVING COUNT(DISTINCT price) > 1
                ) as changed
            """)

            return {
                "total_snapshots": total_snapshots,
                "unique_properties": unique_properties,
                "average_price": f"£{avg_price:,.2f}" if avg_price else "N/A",
                "properties_with_price_changes": price_changes or 0
            }
