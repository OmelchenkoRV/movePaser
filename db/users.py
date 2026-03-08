"""
User Management Module

Provides functions for user authentication and account management.
Follows PostgreSQL best practices from pg-aiguide.

Note: For production, integrate with proper authentication library like:
- FastAPI: fastapi-users, fastapi-security
- Django: django.contrib.auth
- Flask: Flask-Login, Flask-Security
"""
import asyncpg
import hashlib
import secrets
from typing import Optional, List, Dict
from datetime import datetime, timedelta


class UsersManager:
    """Manager for user accounts and authentication"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @staticmethod
    def hash_password(password: str) -> str:
        """
        Hash password using SHA-256 (basic example)

        IMPORTANT: For production, use proper password hashing:
        - bcrypt (recommended): pip install bcrypt
        - argon2 (most secure): pip install argon2-cffi
        - passlib for abstraction: pip install passlib

        Example with bcrypt:
            import bcrypt
            return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

        Args:
            password: Plain text password

        Returns:
            Hashed password
        """
        # Basic SHA-256 hash (NOT SECURE for production!)
        # Use bcrypt/argon2 in production
        return hashlib.sha256(password.encode()).hexdigest()

    @staticmethod
    def verify_password(password: str, password_hash: str) -> bool:
        """
        Verify password against hash

        IMPORTANT: Use proper verification in production:
            import bcrypt
            return bcrypt.checkpw(password.encode(), password_hash.encode())

        Args:
            password: Plain text password to verify
            password_hash: Stored password hash

        Returns:
            True if password matches, False otherwise
        """
        # Basic SHA-256 verification (NOT SECURE for production!)
        return hashlib.sha256(password.encode()).hexdigest() == password_hash

    async def create_user(
        self,
        email: str,
        password: str,
        name: Optional[str] = None,
        role: str = 'user',
        is_active: bool = True
    ) -> Dict:
        """
        Create new user account

        Args:
            email: User email (unique)
            password: Plain text password (will be hashed)
            name: User's full name
            role: User role ('user', 'admin', 'moderator')
            is_active: Whether account is active

        Returns:
            Dict with user_id, email, created_at

        Raises:
            asyncpg.UniqueViolationError: If email already exists
        """
        password_hash = self.hash_password(password)

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO users (email, password_hash, name, role, is_active)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING id, email, name, role, is_active, created_at
            """, email.lower().strip(), password_hash, name, role, is_active)

            return dict(row)

    async def get_user_by_id(self, user_id: int) -> Optional[Dict]:
        """
        Get user by ID

        Args:
            user_id: User ID

        Returns:
            User record or None if not found
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT
                    id, email, name, is_active, is_verified,
                    created_at, updated_at, last_login_at, role, preferences
                FROM users
                WHERE id = $1
            """, user_id)

            return dict(row) if row else None

    async def get_user_by_email(self, email: str) -> Optional[Dict]:
        """
        Get user by email (case-insensitive)

        Args:
            email: User email

        Returns:
            User record or None if not found
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT
                    id, email, password_hash, name, is_active, is_verified,
                    created_at, updated_at, last_login_at, role, preferences
                FROM users
                WHERE LOWER(email) = LOWER($1)
            """, email.strip())

            return dict(row) if row else None

    async def authenticate(
        self,
        email: str,
        password: str
    ) -> Optional[Dict]:
        """
        Authenticate user with email and password

        Args:
            email: User email
            password: Plain text password

        Returns:
            User record (without password_hash) if authenticated, None otherwise
        """
        user = await self.get_user_by_email(email)

        if not user:
            return None

        # Check if account is active
        if not user['is_active']:
            return None

        # Verify password
        if not self.verify_password(password, user['password_hash']):
            return None

        # Update last login timestamp
        await self.update_last_login(user['id'])

        # Remove password_hash from returned dict
        user.pop('password_hash', None)

        return user

    async def update_last_login(self, user_id: int) -> None:
        """
        Update user's last login timestamp

        Args:
            user_id: User ID
        """
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE users
                SET last_login_at = now()
                WHERE id = $1
            """, user_id)

    async def update_user(
        self,
        user_id: int,
        **fields
    ) -> Optional[Dict]:
        """
        Update user fields

        Args:
            user_id: User ID
            **fields: Fields to update (name, email, is_active, etc.)

        Returns:
            Updated user record or None if user not found
        """
        # Build SET clause dynamically
        set_clauses = []
        values = []
        param_num = 1

        for field, value in fields.items():
            if field == 'password':
                # Hash password if updating
                set_clauses.append(f"password_hash = ${param_num}")
                values.append(self.hash_password(value))
            elif field in ('name', 'email', 'is_active', 'is_verified', 'role'):
                set_clauses.append(f"{field} = ${param_num}")
                values.append(value)
            param_num += 1

        if not set_clauses:
            return await self.get_user_by_id(user_id)

        values.append(user_id)
        query = f"""
            UPDATE users
            SET {', '.join(set_clauses)}
            WHERE id = ${param_num}
            RETURNING id, email, name, is_active, is_verified, role, updated_at
        """

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(query, *values)
            return dict(row) if row else None

    async def deactivate_user(self, user_id: int) -> bool:
        """
        Deactivate user account

        Args:
            user_id: User ID

        Returns:
            True if deactivated, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET is_active = false,
                    deactivated_at = now()
                WHERE id = $1
            """, user_id)

            return result == "UPDATE 1"

    async def activate_user(self, user_id: int) -> bool:
        """
        Activate user account

        Args:
            user_id: User ID

        Returns:
            True if activated, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET is_active = true,
                    deactivated_at = NULL
                WHERE id = $1
            """, user_id)

            return result == "UPDATE 1"

    async def verify_email(self, user_id: int) -> bool:
        """
        Mark user's email as verified

        Args:
            user_id: User ID

        Returns:
            True if verified, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET is_verified = true
                WHERE id = $1
            """, user_id)

            return result == "UPDATE 1"

    async def change_password(
        self,
        user_id: int,
        old_password: str,
        new_password: str
    ) -> bool:
        """
        Change user password

        Args:
            user_id: User ID
            old_password: Current password
            new_password: New password

        Returns:
            True if changed, False if old password incorrect or user not found
        """
        # Get user to verify old password
        user = await self.get_user_by_id(user_id)
        if not user:
            return False

        # Get password hash
        async with self.pool.acquire() as conn:
            password_hash = await conn.fetchval(
                "SELECT password_hash FROM users WHERE id = $1",
                user_id
            )

            if not password_hash:
                return False

            # Verify old password
            if not self.verify_password(old_password, password_hash):
                return False

            # Update to new password
            new_hash = self.hash_password(new_password)
            result = await conn.execute("""
                UPDATE users
                SET password_hash = $1
                WHERE id = $2
            """, new_hash, user_id)

            return result == "UPDATE 1"

    async def update_preferences(
        self,
        user_id: int,
        preferences: dict
    ) -> bool:
        """
        Update user preferences (merges with existing)

        Args:
            user_id: User ID
            preferences: Dict with preferences to update

        Returns:
            True if updated, False if user not found
        """
        import json
        preferences_json = json.dumps(preferences)

        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET preferences = preferences || $1::jsonb
                WHERE id = $2
            """, preferences_json, user_id)

            return result == "UPDATE 1"

    async def get_users(
        self,
        limit: int = 100,
        offset: int = 0,
        role: Optional[str] = None,
        is_active: Optional[bool] = None
    ) -> List[Dict]:
        """
        Get list of users with optional filters

        Args:
            limit: Maximum number of users to return
            offset: Number of users to skip
            role: Filter by role
            is_active: Filter by active status

        Returns:
            List of user records
        """
        where_clauses = []
        values = []
        param_num = 1

        if role is not None:
            where_clauses.append(f"role = ${param_num}")
            values.append(role)
            param_num += 1

        if is_active is not None:
            where_clauses.append(f"is_active = ${param_num}")
            values.append(is_active)
            param_num += 1

        where_clause = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        values.extend([limit, offset])
        query = f"""
            SELECT
                id, email, name, is_active, is_verified,
                created_at, last_login_at, role
            FROM users
            {where_clause}
            ORDER BY created_at DESC
            LIMIT ${param_num} OFFSET ${param_num + 1}
        """

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, *values)
            return [dict(row) for row in rows]

    async def get_stats(self) -> Dict:
        """
        Get user statistics

        Returns:
            Dict with user statistics
        """
        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow("""
                SELECT
                    COUNT(*) as total_users,
                    COUNT(*) FILTER (WHERE is_active = true) as active_users,
                    COUNT(*) FILTER (WHERE is_verified = true) as verified_users,
                    COUNT(*) FILTER (WHERE role = 'admin') as admin_count,
                    COUNT(*) FILTER (WHERE created_at >= now() - interval '30 days') as new_users_30d,
                    COUNT(*) FILTER (WHERE last_login_at >= now() - interval '7 days') as active_last_7d
                FROM users
            """)

            return dict(stats)

    async def delete_user(self, user_id: int) -> bool:
        """
        Delete user account (hard delete)

        CAUTION: This permanently deletes the user.
        Consider soft delete (deactivate_user) instead.

        Args:
            user_id: User ID

        Returns:
            True if deleted, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                DELETE FROM users
                WHERE id = $1
            """, user_id)

            return result == "DELETE 1"

    async def enable_notifications(self, user_id: int) -> bool:
        """
        Enable email notifications for a user

        Args:
            user_id: User ID

        Returns:
            True if updated, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET send_notification = true
                WHERE id = $1
            """, user_id)

            return result == "UPDATE 1"

    async def disable_notifications(self, user_id: int) -> bool:
        """
        Disable email notifications for a user

        Args:
            user_id: User ID

        Returns:
            True if updated, False if user not found
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE users
                SET send_notification = false
                WHERE id = $1
            """, user_id)

            return result == "UPDATE 1"

    async def get_notification_recipients(self) -> List[Dict]:
        """
        Get all users who should receive email notifications

        Returns:
            List of users with send_notification=true and is_active=true
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, email, name, created_at
                FROM users
                WHERE send_notification = true
                  AND is_active = true
                ORDER BY email
            """)

            return [dict(row) for row in rows]
