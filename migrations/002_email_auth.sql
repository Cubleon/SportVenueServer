-- Apply before deployment if AUTO_CREATE_TABLES=false. Safe to repeat.
BEGIN;
ALTER TABLE users ALTER COLUMN phone DROP NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(254);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);
CREATE TABLE IF NOT EXISTS email_auth_challenges (
    id UUID PRIMARY KEY,
    email VARCHAR(254) NOT NULL,
    client_ip VARCHAR(45),
    code_hash VARCHAR(128) NOT NULL,
    provider_email_id VARCHAR(80),
    attempts INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- CREATE TABLE IF NOT EXISTS does not upgrade existing email challenges.
ALTER TABLE email_auth_challenges
    ADD COLUMN IF NOT EXISTS provider_email_id VARCHAR(80);
CREATE INDEX IF NOT EXISTS ix_email_auth_challenges_email ON email_auth_challenges (email);
CREATE INDEX IF NOT EXISTS ix_email_auth_challenges_client_ip ON email_auth_challenges (client_ip);
CREATE INDEX IF NOT EXISTS ix_email_auth_challenges_expires_at ON email_auth_challenges (expires_at);
COMMIT;
