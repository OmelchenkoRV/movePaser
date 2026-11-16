"""
Test suite for email repository layer

Run with pytest:
    pytest tests/integration/test_email_repositories.py -v
"""
import uuid

import pytest
import asyncpg
from datetime import datetime, timedelta
from db.config import DB_CONFIG
from workers.email.repositories import (
    PropertyRepository,
    UserRepository,
    NotificationRepository
)
from workers.email.models import PropertySnapshot, ChangeType

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


@pytest.mark.asyncio
async def test_user_repository_get_recipients():
    """Test UserRepository.get_notification_recipients()"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        user_repo = UserRepository(conn)
        recipients = await user_repo.get_notification_recipients()

        assert isinstance(recipients, list)
        # Should have at least one user or be empty (both valid)
        if recipients:
            first = recipients[0]
            assert hasattr(first, 'email')
            assert hasattr(first, 'id')
            assert hasattr(first, 'display_name')
            assert first.email is not None

    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_property_repository_get_unsent_snapshots():
    """Test PropertyRepository.get_unsent_snapshots_for_user()"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        user_repo = UserRepository(conn)
        recipients = await user_repo.get_notification_recipients()

        if not recipients:
            pytest.skip("No users with notifications enabled")

        prop_repo = PropertyRepository(conn)
        user_id = recipients[0].id

        snapshots = await prop_repo.get_unsent_snapshots_for_user(
            user_id=user_id,
            lookback_hours=24
        )

        assert isinstance(snapshots, list)
        # Snapshots can be empty (no new properties)
        if snapshots:
            first = snapshots[0]
            assert hasattr(first, 'listing_id')
            assert hasattr(first, 'price')
            assert hasattr(first, 'change_type')
            assert first.listing_id is not None

    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_notification_repository_structure():
    """Test NotificationRepository instantiation"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        notif_repo = NotificationRepository(conn)
        assert notif_repo.conn is not None
        # Structure test only - not calling mark_snapshots_as_notified
        # to avoid creating test data

    finally:
        await conn.close()


def test_property_snapshot_model_properties_unit():
    """Test PropertySnapshot model properties with mock data (unit test)"""
    # Test NEW property
    new_snapshot = PropertySnapshot(
        snapshot_id=1,
        listing_id='123456',
        url='https://www.rightmove.co.uk/properties/123456',
        price=450000,
        bedrooms='3',
        property_type='House',
        offer_type='For sale',
        status='Available',
        display_address='Test Address',
        description='Test description',
        added_on='2026-04-01',
        reduced_on=None,
        created_at=datetime.now(),
        change_type=ChangeType.NEW
    )

    assert hasattr(new_snapshot, 'is_new')
    assert hasattr(new_snapshot, 'is_price_reduced')
    assert hasattr(new_snapshot, 'is_price_increased')
    assert new_snapshot.is_new is True
    assert new_snapshot.is_price_reduced is False
    assert new_snapshot.is_price_increased is False

    # Test PRICE_REDUCED property
    price_reduced_snapshot = PropertySnapshot(
        snapshot_id=2,
        listing_id='234567',
        url='https://www.rightmove.co.uk/properties/234567',
        price=400000,
        bedrooms='3',
        property_type='House',
        offer_type='For sale',
        status='Available',
        display_address='Test Address',
        description='Test description',
        added_on='2026-04-01',
        reduced_on='2026-04-08',
        created_at=datetime.now(),
        change_type=ChangeType.PRICE_CHANGE,
        previous_price=450000
    )

    assert price_reduced_snapshot.is_new is False
    assert price_reduced_snapshot.is_price_reduced is True
    assert price_reduced_snapshot.is_price_increased is False

    # Test PRICE_INCREASED property
    price_increased_snapshot = PropertySnapshot(
        snapshot_id=3,
        listing_id='345678',
        url='https://www.rightmove.co.uk/properties/345678',
        price=500000,
        bedrooms='3',
        property_type='House',
        offer_type='For sale',
        status='Available',
        display_address='Test Address',
        description='Test description',
        added_on='2026-04-01',
        reduced_on=None,
        created_at=datetime.now(),
        change_type=ChangeType.PRICE_CHANGE,
        previous_price=450000
    )

    assert price_increased_snapshot.is_new is False
    assert price_increased_snapshot.is_price_reduced is False
    assert price_increased_snapshot.is_price_increased is True


@pytest.mark.asyncio
async def test_property_snapshot_model_properties_integration():
    """Test PropertySnapshot model properties from database (integration test)"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        user_repo = UserRepository(conn)
        recipients = await user_repo.get_notification_recipients()

        if not recipients:
            pytest.skip("No users with notifications enabled")

        prop_repo = PropertyRepository(conn)
        snapshots = await prop_repo.get_unsent_snapshots_for_user(
            user_id=recipients[0].id,
            lookback_hours=168  # 1 week
        )

        if not snapshots:
            pytest.skip("No snapshots available for testing")

        snapshot = snapshots[0]
        # Test model properties
        assert hasattr(snapshot, 'is_new')
        assert hasattr(snapshot, 'is_price_reduced')
        assert hasattr(snapshot, 'is_price_increased')
        assert isinstance(snapshot.is_new, bool)

    finally:
        await conn.close()


async def _ensure_status(conn, name: str) -> int:
    """Return statuses.id for `name`, creating the row if missing.
    Case-insensitive lookup so a pre-existing 'SOLD STC' (or 'Sold STC')
    is reused."""
    sid = await conn.fetchval(
        "SELECT id FROM statuses WHERE UPPER(name) = UPPER($1) LIMIT 1",
        name,
    )
    if sid is not None:
        return sid
    return await conn.fetchval(
        "INSERT INTO statuses (name) VALUES ($1) RETURNING id", name
    )


async def _properties_column_exists(conn, column_name: str) -> bool:
    """Schema introspection. The properties table has had columns added
    and dropped across migrations (e.g. `url`, `full_address`,
    `address_line1`) and different deployments have different shapes -
    this lets a single test work everywhere by only naming columns that
    actually exist."""
    return await conn.fetchval(
        """SELECT EXISTS (
              SELECT 1 FROM information_schema.columns
              WHERE table_name = 'listing_snapshots' AND column_name = $1
           )""",
        column_name,
    )


async def _insert_snapshot_pair(
    conn,
    listing_id: str,
    first_status_id,    # may be None for "available"
    second_status_id,
    first_created_at,
    second_created_at,
    has_url_column: bool,
) -> None:
    """Insert two snapshots for the same property at given timestamps.
    Conditionally satisfies the `url NOT NULL` constraint when the
    column exists in this deployment's schema."""
    url = f"https://www.rightmove.co.uk/properties/{listing_id}"
    if has_url_column:
        await conn.execute(
            """INSERT INTO listing_snapshots (id, listing_id, url, status_id, price, created_at)
               VALUES (gen_random_uuid(), $1, $2, $3, 300000, $4),
                      (gen_random_uuid(), $1, $2, $5, 300000, $6)""",
            listing_id, url,
            first_status_id, first_created_at,
            second_status_id, second_created_at,
        )
    else:
        await conn.execute(
            """INSERT INTO listing_snapshots (id, listing_id, status_id, price, created_at)
               VALUES (gen_random_uuid(), $1, $2, 300000, $3),
                      (gen_random_uuid(), $1, $4, 300000, $5)""",
            listing_id,
            first_status_id, first_created_at,
            second_status_id, second_created_at,
        )


@pytest.mark.asyncio
async def test_get_unsent_snapshots_suppresses_inactive_to_off_the_market():
    """Regression guard for the email-suppression rule in
    workers/email/repositories.py::get_unsent_snapshots_for_user.

    Lifecycle: SOLD STC -> OFF THE MARKET is an *expected sequel*. The
    SOLD STC notification already conveyed the actionable signal;
    following up with an OFF THE MARKET email would be noise. So the OFF
    THE MARKET snapshot must be filtered from the unsent list (the
    snapshot row itself stays in the DB - this is an email-gate filter,
    not a data filter).

    Control: when there is NO prior inactive badge (previous_status is
    NULL = available with no badge), an OFF THE MARKET transition IS
    useful (the agent withdrew the listing without a sale). That row
    must still appear.

    Isolation: all writes happen inside a transaction that is rolled
    back, so the test never leaves data in the target database.
    """
    conn = await asyncpg.connect(**DB_CONFIG)
    tr = conn.transaction()
    await tr.start()
    try:
        # Unique identifiers - the rollback covers us, but using UUIDs
        # means a half-rolled-back failure still leaves no collisions.
        # Kept short to fit any plausible VARCHAR width on listing_id
        # (deployed schemas have ranged from 15 -> 50 across migrations).
        suffix = uuid.uuid4().hex[:6]
        pid_suppress_sold = f"TS_{suffix}"
        pid_suppress_under = f"TU_{suffix}"
        pid_keep_available = f"TK_{suffix}"

        user_id = await conn.fetchval(
            """INSERT INTO users (email, name, is_active, send_notification)
               VALUES ($1, 'Test User', true, true)
               RETURNING id""",
            f"test-suppress-{suffix}@example.invalid",
        )

        sold_stc_id = await _ensure_status(conn, "SOLD STC")
        under_offer_id = await _ensure_status(conn, "UNDER OFFER")
        off_market_id = await _ensure_status(conn, "OFF THE MARKET")
        has_url = await _properties_column_exists(conn, "url")

        now = datetime.now()
        old = now - timedelta(hours=2)
        recent = now - timedelta(hours=1)

        # SUPPRESS case 1: SOLD STC -> OFF THE MARKET
        await _insert_snapshot_pair(
            conn, pid_suppress_sold, sold_stc_id, off_market_id, old, recent, has_url,
        )
        # SUPPRESS case 2: UNDER OFFER -> OFF THE MARKET
        await _insert_snapshot_pair(
            conn, pid_suppress_under, under_offer_id, off_market_id, old, recent, has_url,
        )
        # CONTROL: NULL (available) -> OFF THE MARKET (withdrew, no prior sale)
        await _insert_snapshot_pair(
            conn, pid_keep_available, None, off_market_id, old, recent, has_url,
        )

        repo = PropertyRepository(conn)
        snapshots = await repo.get_unsent_snapshots_for_user(
            user_id=user_id, lookback_hours=24,
        )

        def off_market_rows(pid):
            return [
                s for s in snapshots
                if s.listing_id == pid and (s.status or "").upper() == "OFF THE MARKET"
            ]

        # --- Suppression assertions ---
        assert off_market_rows(pid_suppress_sold) == [], (
            "SOLD STC -> OFF THE MARKET follow-up email must be suppressed; "
            f"got {len(off_market_rows(pid_suppress_sold))} snapshot(s)"
        )
        assert off_market_rows(pid_suppress_under) == [], (
            "UNDER OFFER -> OFF THE MARKET follow-up email must be suppressed; "
            f"got {len(off_market_rows(pid_suppress_under))} snapshot(s)"
        )

        # --- Control assertion: the non-suppressed OFF THE MARKET still appears ---
        keep_hits = off_market_rows(pid_keep_available)
        assert len(keep_hits) == 1, (
            "Available -> OFF THE MARKET (no prior sale) must still notify; "
            f"got {len(keep_hits)} snapshot(s)"
        )

        # --- Sanity check: the initial inactive snapshots themselves are
        # still returned (they are the snapshots the user WOULD have been
        # emailed about earlier; the suppression only filters the OFF THE
        # MARKET follow-up, never the parent transition). ---
        suppressed_initial_sold = [
            s for s in snapshots
            if s.listing_id == pid_suppress_sold
               and (s.status or "").upper() == "SOLD STC"
        ]
        assert len(suppressed_initial_sold) == 1, (
            "The original SOLD STC snapshot itself must NOT be suppressed; "
            "only the OFF THE MARKET follow-up should be filtered"
        )
    finally:
        await tr.rollback()
        await conn.close()
