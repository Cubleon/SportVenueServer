-- Apply after migrations 001–008. Safe to repeat; data removal is a separate operation.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS login VARCHAR(64);
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR(256);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_login ON users (login);
CREATE TABLE IF NOT EXISTS registration_attempts (
    id UUID PRIMARY KEY,
    client_ip VARCHAR(45) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_registration_attempts_client_ip ON registration_attempts (client_ip);
CREATE INDEX IF NOT EXISTS ix_registration_attempts_created_at ON registration_attempts (created_at);
COMMIT;
