-- Migration: Add email_batches table to store email content once per batch
--
-- Purpose: Prevent duplication when one email contains multiple properties
-- Instead of storing same HTML 13 times, store it once in email_batches
-- and reference it from user_notifications

-- Create email_batches table
CREATE TABLE IF NOT EXISTS email_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    subject TEXT,
    html_content TEXT,
    snapshot_count INTEGER,
    delivery_status TEXT DEFAULT 'sent'
        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced'))
);

-- Create indexes
CREATE INDEX IF NOT EXISTS idx_email_batches_user_sent_at
ON email_batches(user_id, sent_at DESC);

CREATE INDEX IF NOT EXISTS idx_email_batches_sent_at
ON email_batches(sent_at DESC);

-- Add foreign key to user_notifications
ALTER TABLE user_notifications
ADD COLUMN IF NOT EXISTS email_batch_id UUID REFERENCES email_batches(id) ON DELETE SET NULL;

-- Create index on foreign key
CREATE INDEX IF NOT EXISTS idx_user_notifications_batch
ON user_notifications(email_batch_id);

-- Add comments
COMMENT ON TABLE email_batches IS 'Stores email content once per batch. One email may notify about multiple property snapshots.';
COMMENT ON COLUMN email_batches.user_id IS 'User who received this email batch';
COMMENT ON COLUMN email_batches.subject IS 'Email subject line';
COMMENT ON COLUMN email_batches.html_content IS 'Full HTML email body (stored once per batch, not per property)';
COMMENT ON COLUMN email_batches.snapshot_count IS 'Number of property snapshots included in this email';

COMMENT ON COLUMN user_notifications.email_batch_id IS 'Reference to email_batches table. Multiple notifications can share same batch (one email).';

-- Example usage:
--
-- Sending one email with 13 properties:
--
-- 1. Insert into email_batches (once):
--    INSERT INTO email_batches (user_id, subject, html_content, snapshot_count)
--    VALUES (4, 'Property Updates - 13 new', '<html>...</html>', 13)
--    RETURNING id;  -- e.g., returns batch_id = 'abc-123'
--
-- 2. Insert into user_notifications (13 times, referencing same batch):
--    INSERT INTO user_notifications (user_id, property_snapshot_id, email_batch_id)
--    VALUES (4, snapshot_id_1, 'abc-123'),
--           (4, snapshot_id_2, 'abc-123'),
--           ...
--           (4, snapshot_id_13, 'abc-123');
--
-- Result: HTML stored ONCE (in email_batches), referenced 13 times
-- Storage: 20KB (batch) + 13×0.1KB (references) = ~21KB instead of 260KB!

-- Query to get email that notified about a property:
-- SELECT eb.subject, eb.html_content, eb.sent_at
-- FROM user_notifications un
-- JOIN email_batches eb ON eb.id = un.email_batch_id
-- WHERE un.user_id = 4 AND un.property_snapshot_id = 'some-uuid';
