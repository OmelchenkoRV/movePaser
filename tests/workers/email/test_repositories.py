"""
Test suite for email repository layer

Run with pytest:
    pytest tests/workers/email/test_repositories.py -v
"""
import pytest
import asyncpg
from db.config import DB_CONFIG
from workers.email.repositories import (
    PropertyRepository,
    UserRepository,
    NotificationRepository
)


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


@pytest.mark.asyncio
async def test_property_snapshot_model_properties():
    """Test PropertySnapshot model has correct properties"""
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
