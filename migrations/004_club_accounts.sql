-- Existing accounts remain players; ownership is assigned only through club-authenticated APIs.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS account_type VARCHAR(6) NOT NULL DEFAULT 'player';
ALTER TABLE phone_call_challenges ADD COLUMN IF NOT EXISTS account_type VARCHAR(6) NOT NULL DEFAULT 'player';
ALTER TABLE email_auth_challenges ADD COLUMN IF NOT EXISTS account_type VARCHAR(6) NOT NULL DEFAULT 'player';
DO $$
DECLARE item RECORD;
BEGIN
  FOR item IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'users'::regclass AND contype = 'u'
      AND array_length(conkey, 1) = 1
      AND conkey[1] IN (SELECT attnum FROM pg_attribute WHERE attrelid = 'users'::regclass AND attname IN ('phone', 'email'))
  LOOP
    EXECUTE format('ALTER TABLE users DROP CONSTRAINT %I', item.conname);
  END LOOP;
END $$;
DROP INDEX IF EXISTS ix_users_phone;
DROP INDEX IF EXISTS ix_users_email;
CREATE INDEX ix_users_phone ON users (phone);
CREATE INDEX ix_users_email ON users (email);
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_phone_account_type ON users (phone, account_type);
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_account_type ON users (email, account_type);
ALTER TABLE clubs ADD COLUMN IF NOT EXISTS owner_user_id UUID REFERENCES users(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_clubs_owner_user_id ON clubs (owner_user_id);
ALTER TABLE venues ADD COLUMN IF NOT EXISTS managed_schedule BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE venues ADD COLUMN IF NOT EXISTS cancellation_policy TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS venue_availability (
  id UUID PRIMARY KEY,
  venue_id VARCHAR(64) NOT NULL REFERENCES venues(id) ON DELETE CASCADE,
  starts_at TIMESTAMPTZ NOT NULL,
  ends_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT ck_venue_availability_window CHECK (ends_at > starts_at),
  CONSTRAINT uq_venue_availability_window UNIQUE (venue_id, starts_at, ends_at)
);
CREATE INDEX IF NOT EXISTS ix_venue_availability_venue_id ON venue_availability (venue_id);
CREATE INDEX IF NOT EXISTS ix_venue_availability_starts_at ON venue_availability (starts_at);
CREATE INDEX IF NOT EXISTS ix_venue_availability_ends_at ON venue_availability (ends_at);
COMMIT;
