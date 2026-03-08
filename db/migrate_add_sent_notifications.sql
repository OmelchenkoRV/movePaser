-- Migration: Add sent_notifications table for notification deduplication
--
-- Purpose: Track sent notifications to prevent duplicate messages
-- Best practices: Uses PostgreSQL-specific features following pg-aiguide recommendations

-- Create sent_notifications table
CREATE TABLE IF NOT EXISTS sent_notifications (
    -- User who received the notification
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    -- Property the notification is about (TEXT to match properties.property_id)
    property_id TEXT NOT NULL,

    -- Notification template/type (e.g., 'price_drop', 'new_listing', 'status_change')
    template TEXT NOT NULL,

    -- Event that triggered this notification (optional link to processed_events)
    trigger_event_id UUID,

    -- When notification was sent
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Optional: Delivery status
    delivery_status TEXT DEFAULT 'sent'
        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced')),

    -- Optional: Delivery metadata (email ID, push notification ID, etc.)
    delivery_metadata JSONB,

    -- Optional: Notification content snapshot
    content JSONB,

    -- Composite primary key to prevent duplicate notifications
    PRIMARY KEY (user_id, property_id, template)
);

-- Create indexes for common query patterns

-- Index for finding notifications by user
CREATE INDEX IF NOT EXISTS idx_sent_notifications_user_id
    ON sent_notifications(user_id);

-- Index for finding notifications by property
CREATE INDEX IF NOT EXISTS idx_sent_notifications_property_id
    ON sent_notifications(property_id);

-- Index for time-based queries
CREATE INDEX IF NOT EXISTS idx_sent_notifications_sent_at
    ON sent_notifications(sent_at DESC);

-- Index for template type queries
CREATE INDEX IF NOT EXISTS idx_sent_notifications_template
    ON sent_notifications(template);

-- Composite index for user + time queries
CREATE INDEX IF NOT EXISTS idx_sent_notifications_user_time
    ON sent_notifications(user_id, sent_at DESC);

-- Index for trigger event lookups
CREATE INDEX IF NOT EXISTS idx_sent_notifications_trigger_event
    ON sent_notifications(trigger_event_id)
    WHERE trigger_event_id IS NOT NULL;

-- Partial index for failed deliveries
CREATE INDEX IF NOT EXISTS idx_sent_notifications_failed
    ON sent_notifications(sent_at DESC)
    WHERE delivery_status = 'failed';

-- Add comments for documentation
COMMENT ON TABLE sent_notifications IS 'Tracks sent notifications to prevent duplicates and for audit trail';
COMMENT ON COLUMN sent_notifications.user_id IS 'User who received the notification (FK to users.id)';
COMMENT ON COLUMN sent_notifications.property_id IS 'Property the notification is about (matches properties.property_id)';
COMMENT ON COLUMN sent_notifications.template IS 'Notification type: price_drop, new_listing, status_change, etc.';
COMMENT ON COLUMN sent_notifications.trigger_event_id IS 'Event that triggered this notification (optional FK to processed_events.event_id)';
COMMENT ON COLUMN sent_notifications.sent_at IS 'When notification was sent';
COMMENT ON COLUMN sent_notifications.delivery_status IS 'Delivery status: sent, delivered, failed, bounced';
COMMENT ON COLUMN sent_notifications.delivery_metadata IS 'Delivery metadata (email ID, push notification ID, etc.)';
COMMENT ON COLUMN sent_notifications.content IS 'Notification content snapshot';

-- Example queries for using this table:

-- Check if notification already sent (deduplication)
-- SELECT EXISTS(
--     SELECT 1 FROM sent_notifications
--     WHERE user_id = $1
--     AND property_id = $2
--     AND template = $3
-- );

-- Record a sent notification
-- INSERT INTO sent_notifications (user_id, property_id, template, trigger_event_id)
-- VALUES ($1, $2, $3, $4)
-- ON CONFLICT (user_id, property_id, template) DO NOTHING;

-- Get user's notification history
-- SELECT property_id, template, sent_at, delivery_status
-- FROM sent_notifications
-- WHERE user_id = $1
-- ORDER BY sent_at DESC
-- LIMIT 100;

-- Get notifications for a property
-- SELECT user_id, template, sent_at
-- FROM sent_notifications
-- WHERE property_id = $1
-- ORDER BY sent_at DESC;

-- Get notification statistics by template
-- SELECT
--     template,
--     COUNT(*) as total_sent,
--     COUNT(*) FILTER (WHERE delivery_status = 'delivered') as delivered,
--     COUNT(*) FILTER (WHERE delivery_status = 'failed') as failed,
--     COUNT(DISTINCT user_id) as unique_users,
--     COUNT(DISTINCT property_id) as unique_properties
-- FROM sent_notifications
-- WHERE sent_at >= now() - interval '30 days'
-- GROUP BY template
-- ORDER BY total_sent DESC;

-- Find users who haven't been notified about a property
-- SELECT u.id, u.email
-- FROM users u
-- WHERE u.is_active = true
-- AND NOT EXISTS (
--     SELECT 1 FROM sent_notifications sn
--     WHERE sn.user_id = u.id
--     AND sn.property_id = $1
--     AND sn.template = $2
-- );

-- Get failed notifications for retry
-- SELECT user_id, property_id, template, sent_at, delivery_metadata
-- FROM sent_notifications
-- WHERE delivery_status = 'failed'
-- AND sent_at >= now() - interval '24 hours'
-- ORDER BY sent_at DESC;

-- Delete old notification records (retention policy)
-- DELETE FROM sent_notifications
-- WHERE sent_at < now() - interval '90 days'
-- RETURNING COUNT(*);
