-- Migration: Add send_notification column to users table
--
-- Purpose: Allow users to opt-in/opt-out of email notifications
-- Default: TRUE (all existing users will receive notifications by default)

-- Add send_notification column
ALTER TABLE users
ADD COLUMN IF NOT EXISTS send_notification BOOLEAN NOT NULL DEFAULT true;

-- Create index for efficient notification recipient queries
CREATE INDEX IF NOT EXISTS idx_users_send_notification
    ON users(send_notification)
    WHERE send_notification = true AND is_active = true;

-- Add comment for documentation
COMMENT ON COLUMN users.send_notification IS 'Whether user should receive email notifications (true = send, false = do not send)';

-- Example queries:

-- Get all users who should receive notifications
-- SELECT id, email, name
-- FROM users
-- WHERE send_notification = true
--   AND is_active = true
-- ORDER BY created_at;

-- Disable notifications for a user
-- UPDATE users
-- SET send_notification = false
-- WHERE id = $1;

-- Enable notifications for a user
-- UPDATE users
-- SET send_notification = true
-- WHERE id = $1;

-- Count notification recipients
-- SELECT COUNT(*)
-- FROM users
-- WHERE send_notification = true
--   AND is_active = true;
