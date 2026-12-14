DO $$
BEGIN
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS show_public_profile BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS terms_version VARCHAR(80),
    ADD COLUMN IF NOT EXISTS terms_accepted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS consent_version VARCHAR(80),
    ADD COLUMN IF NOT EXISTS consent_accepted_at TIMESTAMPTZ;

ALTER TABLE clubs
    ADD COLUMN IF NOT EXISTS free_cancel_hours INTEGER NOT NULL DEFAULT 24,
    ADD COLUMN IF NOT EXISTS confirmation_cutoff_minutes INTEGER NOT NULL DEFAULT 60;

ALTER TABLE bookings
    ADD COLUMN IF NOT EXISTS free_cancel_until TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS club_status VARCHAR(9),
    ADD COLUMN IF NOT EXISTS club_confirmed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS club_response_deadline_at TIMESTAMPTZ;

ALTER TABLE booking_shares
    ADD COLUMN IF NOT EXISTS released_for_refund BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS refund_amount INTEGER,
    ADD COLUMN IF NOT EXISTS expense_report_until TIMESTAMPTZ;

ALTER TABLE booking_shares DROP CONSTRAINT IF EXISTS uq_booking_share_user;

CREATE UNIQUE INDEX IF NOT EXISTS uq_booking_active_share_user
    ON booking_shares (booking_id, user_id) WHERE NOT released_for_refund;

UPDATE booking_shares
SET refund_amount = amount
WHERE status IN ('refund_due', 'refunded')
  AND refund_amount IS NULL AND expense_report_until IS NULL;
END $$;
