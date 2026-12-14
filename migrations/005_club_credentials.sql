-- Issued username/password credentials for clubs. Existing accounts and sessions are retained.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS club_login VARCHAR(64);
ALTER TABLE users ADD COLUMN IF NOT EXISTS club_password_hash VARCHAR(256);
ALTER TABLE users ADD COLUMN IF NOT EXISTS club_name VARCHAR(160);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_club_login ON users (club_login);
CREATE TABLE IF NOT EXISTS club_login_attempts (
  id UUID PRIMARY KEY,
  login VARCHAR(64) NOT NULL,
  client_ip VARCHAR(45),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_club_login_attempts_login ON club_login_attempts (login);
CREATE INDEX IF NOT EXISTS ix_club_login_attempts_client_ip ON club_login_attempts (client_ip);
CREATE INDEX IF NOT EXISTS ix_club_login_attempts_created_at ON club_login_attempts (created_at);
COMMIT;
