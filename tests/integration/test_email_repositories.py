"""
Test suite for email repository layer

Run with pytest:
    pytest tests/integration/test_email_repositories.py -v
"""
import pytest
import asyncpg
from datetime import datetime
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
            assert hasattr(first, 'property_id')
            assert hasattr(first, 'price')
            assert hasattr(first, 'change_type')
            assert first.property_id is not None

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
        property_id='123456',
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
        property_id='234567',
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
        property_id='345678',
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
