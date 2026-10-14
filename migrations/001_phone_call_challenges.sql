-- Run before deploying the call-check API when AUTO_CREATE_TABLES=false.
-- Legacy phone_auth_challenges are intentionally left untouched and unused.
BEGIN;
CREATE TABLE IF NOT EXISTS phone_call_challenges (
    id UUID PRIMARY KEY,
    phone VARCHAR(20) NOT NULL,
    provider_check_id VARCHAR(80) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_phone_call_challenges_phone
    ON phone_call_challenges (phone);
CREATE INDEX IF NOT EXISTS ix_phone_call_challenges_expires_at
    ON phone_call_challenges (expires_at);
COMMIT;
