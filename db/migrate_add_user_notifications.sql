-- Migration: Add user_notifications table for tracking sent property notifications
--
-- Purpose: Track which property snapshots have been sent to which users
-- This prevents duplicate notifications and enables per-user notification tracking

-- Create user_notifications table
CREATE TABLE IF NOT EXISTS user_notifications (
    -- User who was notified
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    -- Specific property snapshot that was notified
    -- Each row in properties table is a snapshot (same property_id, different created_at)
    property_snapshot_id UUID NOT NULL REFERENCES properties(id) ON DELETE CASCADE,

    -- When notification was sent
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Delivery status tracking
    delivery_status TEXT DEFAULT 'sent'
        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced')),

    -- Optional: Store what was sent for audit
    notification_content JSONB,

    -- Primary key: each user can be notified about each snapshot once
    PRIMARY KEY (user_id, property_snapshot_id)
);

-- Create indexes for common queries

-- Index for finding user's notification history
CREATE INDEX IF NOT EXISTS idx_user_notifications_user_sent_at
ON user_notifications(user_id, sent_at DESC);

-- Index for finding recent notifications across all users
CREATE INDEX IF NOT EXISTS idx_user_notifications_sent_at
ON user_notifications(sent_at DESC);

-- Index for finding failed deliveries
CREATE INDEX IF NOT EXISTS idx_user_notifications_failed
ON user_notifications(delivery_status)
WHERE delivery_status = 'failed';

-- Index for finding notifications by property
CREATE INDEX IF NOT EXISTS idx_user_notifications_property
ON user_notifications(property_snapshot_id);

-- Add comments for documentation
COMMENT ON TABLE user_notifications IS 'Tracks which property snapshots have been notified to which users. Prevents duplicate notifications and enables per-user tracking.';
COMMENT ON COLUMN user_notifications.user_id IS 'User who received the notification';
COMMENT ON COLUMN user_notifications.property_snapshot_id IS 'Specific snapshot (properties.id) that was notified. Each property change creates a new snapshot.';
COMMENT ON COLUMN user_notifications.sent_at IS 'Timestamp when notification was sent';
COMMENT ON COLUMN user_notifications.delivery_status IS 'Email delivery status: sent, delivered, failed, bounced';
COMMENT ON COLUMN user_notifications.notification_content IS 'Optional: Stores what was sent for audit trail (subject, body summary, etc.)';

-- Example queries:

-- Get unsent snapshots for a user
-- SELECT p.* FROM properties p
-- LEFT JOIN user_notifications un
--   ON un.property_snapshot_id = p.id AND un.user_id = $1
-- WHERE un.user_id IS NULL
--   AND p.created_at >= now() - interval '24 hours'
-- ORDER BY p.created_at DESC;

-- Get user's notification history
-- SELECT p.property_id, p.price, un.sent_at, un.delivery_status
-- FROM user_notifications un
-- JOIN properties p ON p.id = un.property_snapshot_id
-- WHERE un.user_id = $1
-- ORDER BY un.sent_at DESC
-- LIMIT 50;

-- Get notification stats per user
-- SELECT u.email, COUNT(*) as total_notifications
-- FROM users u
-- JOIN user_notifications un ON un.user_id = u.id
-- GROUP BY u.id, u.email
-- ORDER BY total_notifications DESC;

-- Mark failed notification for retry
-- UPDATE user_notifications
-- SET delivery_status = 'sent', sent_at = now()
-- WHERE user_id = $1 AND property_snapshot_id = $2;

-- Delete notification to resend
-- DELETE FROM user_notifications
-- WHERE user_id = $1 AND property_snapshot_id = $2;
