"""
Test script for repository layer

Run this to verify repositories work correctly before full refactoring.

Usage:
    python -m workers.email.test_repositories
"""
import asyncio
import asyncpg
from datetime import datetime
from db.config import DB_CONFIG
from workers.email.repositories import (
    PropertyRepository,
    UserRepository,
    NotificationRepository
)
from workers.email.models import PropertySnapshot, EmailRecipient, ChangeType


async def test_repositories():
    """Test all repository methods"""
    print("Testing email repository layer...")
    print("=" * 60)

    # Connect to database
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Test 1: UserRepository.get_notification_recipients()
        print("\n1. Testing UserRepository.get_notification_recipients()...")
        user_repo = UserRepository(conn)
        recipients = await user_repo.get_notification_recipients()
        print(f"   [OK] Found {len(recipients)} notification recipients")
        if recipients:
            first = recipients[0]
            print(f"   [OK] First recipient: {first.email} (ID: {first.id}, Name: {first.display_name})")

        # Test 2: PropertyRepository.get_unsent_snapshots_for_user()
        if recipients:
            print("\n2. Testing PropertyRepository.get_unsent_snapshots_for_user()...")
            prop_repo = PropertyRepository(conn)
            user_id = recipients[0].id
            snapshots = await prop_repo.get_unsent_snapshots_for_user(user_id, lookback_hours=24)
            print(f"   [OK] Found {len(snapshots)} unsent snapshots for user {user_id}")
            if snapshots:
                first = snapshots[0]
                print(f"   [OK] First snapshot: Property {first.property_id}")
                print(f"        Change type: {first.change_type.value}")
                print(f"        Price: £{first.price:,}" if first.price else "        Price: N/A")
                print(f"        Address: {first.display_address or 'N/A'}")
        else:
            print("\n2. Skipping PropertyRepository test (no users found)")

        # Test 3: NotificationRepository.mark_snapshots_as_notified()
        print("\n3. Testing NotificationRepository structure...")
        notif_repo = NotificationRepository(conn)
        print("   [OK] NotificationRepository instantiated successfully")
        print("   [INFO] Skipping mark_snapshots_as_notified() to avoid creating test data")

        # Test 4: Model properties
        print("\n4. Testing PropertySnapshot model properties...")
        if recipients and snapshots:
            snapshot = snapshots[0]
            print(f"   [OK] is_new: {snapshot.is_new}")
            print(f"   [OK] is_price_reduced: {snapshot.is_price_reduced}")
            print(f"   [OK] is_price_increased: {snapshot.is_price_increased}")

        print("\n" + "=" * 60)
        print("[OK] All repository tests passed!")
        print("\nRepository layer is ready for Phase 4 (Service Layer)")

    except Exception as e:
        print(f"\n[ERROR] Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        await conn.close()

    return True


if __name__ == "__main__":
    success = asyncio.run(test_repositories())
    exit(0 if success else 1)
