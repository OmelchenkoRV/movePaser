-- Migration: Add users table for user authentication and management
--
-- Purpose: Store user accounts with email-based authentication
-- Best practices: Uses PostgreSQL-specific features following pg-aiguide recommendations

-- Create users table
CREATE TABLE IF NOT EXISTS users (
    -- Auto-incrementing primary key (BIGSERIAL = BIGINT GENERATED ALWAYS AS IDENTITY)
    id BIGSERIAL PRIMARY KEY,

    -- Email address (unique identifier for login)
    -- Use TEXT instead of VARCHAR following pg-aiguide
    email TEXT NOT NULL UNIQUE,

    -- Password hash (use bcrypt, argon2, or similar)
    password_hash TEXT,

    -- User's full name
    name TEXT,

    -- Account status
    is_active BOOLEAN NOT NULL DEFAULT true,

    -- Email verification status
    is_verified BOOLEAN NOT NULL DEFAULT false,

    -- Account creation timestamp
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Last update timestamp (automatically updated via trigger)
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Last login timestamp
    last_login_at TIMESTAMPTZ,

    -- Optional: User role/permissions
    role TEXT DEFAULT 'user'
        CHECK (role IN ('user', 'admin', 'moderator')),

    -- Optional: User preferences/settings as JSONB
    preferences JSONB DEFAULT '{}'::jsonb,

    -- Optional: Account deactivation timestamp
    deactivated_at TIMESTAMPTZ
);

-- Create indexes for common query patterns

-- Index for email lookups (login, uniqueness check)
-- Already created implicitly by UNIQUE constraint, but we document it
-- CREATE UNIQUE INDEX users_email_key ON users(email);

-- Case-insensitive email index for flexible login
CREATE INDEX IF NOT EXISTS idx_users_email_lower
    ON users(LOWER(email));

-- Index for active users queries
CREATE INDEX IF NOT EXISTS idx_users_is_active
    ON users(is_active)
    WHERE is_active = true;

-- Index for role-based queries
CREATE INDEX IF NOT EXISTS idx_users_role
    ON users(role);

-- Index for creation date (for analytics)
CREATE INDEX IF NOT EXISTS idx_users_created_at
    ON users(created_at DESC);

-- Composite index for active users by role
CREATE INDEX IF NOT EXISTS idx_users_active_role
    ON users(role, created_at DESC)
    WHERE is_active = true;

-- Function to automatically update updated_at timestamp
CREATE OR REPLACE FUNCTION update_users_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger to auto-update updated_at on every UPDATE
DROP TRIGGER IF EXISTS trigger_users_updated_at ON users;
CREATE TRIGGER trigger_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW
    EXECUTE FUNCTION update_users_updated_at();

-- Add comments for documentation
COMMENT ON TABLE users IS 'User accounts for authentication and authorization';
COMMENT ON COLUMN users.id IS 'Auto-incrementing user ID';
COMMENT ON COLUMN users.email IS 'Unique email address for login';
COMMENT ON COLUMN users.password_hash IS 'Bcrypt/Argon2 password hash';
COMMENT ON COLUMN users.name IS 'User full name';
COMMENT ON COLUMN users.is_active IS 'Whether account is active (false = deactivated)';
COMMENT ON COLUMN users.is_verified IS 'Whether email has been verified';
COMMENT ON COLUMN users.created_at IS 'When account was created';
COMMENT ON COLUMN users.updated_at IS 'When account was last updated (auto-updated)';
COMMENT ON COLUMN users.last_login_at IS 'When user last logged in';
COMMENT ON COLUMN users.role IS 'User role: user, admin, moderator';
COMMENT ON COLUMN users.preferences IS 'User preferences/settings as JSONB';
COMMENT ON COLUMN users.deactivated_at IS 'When account was deactivated (NULL if active)';

-- Example queries for using this table:

-- Create new user
-- INSERT INTO users (email, password_hash, name)
-- VALUES ($1, $2, $3)
-- RETURNING id, email, created_at;

-- Find user by email (case-insensitive)
-- SELECT id, email, password_hash, is_active, is_verified, role
-- FROM users
-- WHERE LOWER(email) = LOWER($1);

-- Update last login timestamp
-- UPDATE users
-- SET last_login_at = now()
-- WHERE id = $1;

-- Deactivate user account
-- UPDATE users
-- SET is_active = false,
--     deactivated_at = now()
-- WHERE id = $1;

-- Get active users count
-- SELECT COUNT(*) FROM users WHERE is_active = true;

-- Get users by role
-- SELECT id, email, name, created_at
-- FROM users
-- WHERE role = $1
-- AND is_active = true
-- ORDER BY created_at DESC;

-- Update user preferences
-- UPDATE users
-- SET preferences = preferences || $2::jsonb
-- WHERE id = $1;

-- Example: Set theme preference
-- UPDATE users
-- SET preferences = jsonb_set(preferences, '{theme}', '"dark"', true)
-- WHERE id = $1;
