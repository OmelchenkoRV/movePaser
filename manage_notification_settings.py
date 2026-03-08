"""
Manage email notification settings for users
"""
import asyncio
import asyncpg
from db.config import DB_CONFIG


async def list_notification_recipients():
    """List all users who will receive notifications"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        users = await conn.fetch("""
            SELECT
                id,
                email,
                name,
                send_notification,
                is_active,
                created_at
            FROM users
            ORDER BY email
        """)

        print('=' * 80)
        print('EMAIL NOTIFICATION RECIPIENTS')
        print('=' * 80)

        if not users:
            print('\n[INFO] No users in database')
            return

        active_recipients = [u for u in users if u['send_notification'] and u['is_active']]

        print(f'\nTotal users: {len(users)}')
        print(f'Active recipients (send_notification=true AND is_active=true): {len(active_recipients)}\n')

        for user in users:
            status = ''
            if user['send_notification'] and user['is_active']:
                status = '[WILL RECEIVE]'
            elif not user['send_notification']:
                status = '[OPTED OUT]'
            elif not user['is_active']:
                status = '[INACTIVE]'

            print(f'{status:20} {user["email"]:40} (ID: {user["id"]}, Name: {user["name"] or "N/A"})')

        print('\n' + '=' * 80)

    finally:
        await conn.close()


async def enable_notifications(email: str):
    """Enable notifications for a user"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE users
            SET send_notification = true
            WHERE LOWER(email) = LOWER($1)
        """, email.strip())

        if result == "UPDATE 1":
            print(f'[SUCCESS] Enabled notifications for {email}')
            return True
        else:
            print(f'[ERROR] User not found: {email}')
            return False

    finally:
        await conn.close()


async def disable_notifications(email: str):
    """Disable notifications for a user"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE users
            SET send_notification = false
            WHERE LOWER(email) = LOWER($1)
        """, email.strip())

        if result == "UPDATE 1":
            print(f'[SUCCESS] Disabled notifications for {email}')
            return True
        else:
            print(f'[ERROR] User not found: {email}')
            return False

    finally:
        await conn.close()


async def add_user(email: str, name: str = None, send_notification: bool = True):
    """Add a new user with notification preference"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        user = await conn.fetchrow("""
            INSERT INTO users (email, name, send_notification, is_active)
            VALUES ($1, $2, $3, true)
            RETURNING id, email, name, send_notification
        """, email.lower().strip(), name, send_notification)

        print(f'[SUCCESS] Added user:')
        print(f'  ID: {user["id"]}')
        print(f'  Email: {user["email"]}')
        print(f'  Name: {user["name"] or "N/A"}')
        print(f'  Notifications: {"Enabled" if user["send_notification"] else "Disabled"}')
        return dict(user)

    except asyncpg.exceptions.UniqueViolationError:
        print(f'[ERROR] User already exists: {email}')
        return None
    finally:
        await conn.close()


async def main():
    import sys

    if len(sys.argv) < 2:
        print('Usage:')
        print('  python manage_notification_settings.py list')
        print('  python manage_notification_settings.py enable <email>')
        print('  python manage_notification_settings.py disable <email>')
        print('  python manage_notification_settings.py add <email> [name]')
        print('\nExamples:')
        print('  python manage_notification_settings.py list')
        print('  python manage_notification_settings.py enable user@example.com')
        print('  python manage_notification_settings.py disable user@example.com')
        print('  python manage_notification_settings.py add user@example.com "John Doe"')
        return

    command = sys.argv[1].lower()

    if command == 'list':
        await list_notification_recipients()

    elif command == 'enable':
        if len(sys.argv) < 3:
            print('[ERROR] Email required')
            print('Usage: python manage_notification_settings.py enable <email>')
            return
        await enable_notifications(sys.argv[2])

    elif command == 'disable':
        if len(sys.argv) < 3:
            print('[ERROR] Email required')
            print('Usage: python manage_notification_settings.py disable <email>')
            return
        await disable_notifications(sys.argv[2])

    elif command == 'add':
        if len(sys.argv) < 3:
            print('[ERROR] Email required')
            print('Usage: python manage_notification_settings.py add <email> [name]')
            return
        email = sys.argv[2]
        name = sys.argv[3] if len(sys.argv) > 3 else None
        await add_user(email, name)

    else:
        print(f'[ERROR] Unknown command: {command}')
        print('Valid commands: list, enable, disable, add')


if __name__ == '__main__':
    asyncio.run(main())
