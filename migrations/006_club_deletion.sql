-- Archive owned locations without removing historical bookings, games, or account credentials.
BEGIN;
ALTER TABLE clubs ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE venues ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS ix_clubs_deleted_at ON clubs (deleted_at);
CREATE INDEX IF NOT EXISTS ix_venues_deleted_at ON venues (deleted_at);
COMMIT;
