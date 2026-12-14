-- Apply after migrations 001–006. Repeatable; preserves existing rows.

BEGIN;

DO $$
DECLARE target_table TEXT;
BEGIN
  FOREACH target_table IN ARRAY ARRAY['users', 'phone_call_challenges', 'email_auth_challenges'] LOOP
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = target_table
                 AND column_name = 'account_type' AND character_maximum_length < 9) THEN
      EXECUTE format('ALTER TABLE %I ALTER COLUMN account_type TYPE VARCHAR(9)', target_table);
    END IF;
  END LOOP;
END $$;

ALTER TABLE users ADD COLUMN IF NOT EXISTS moderator_login VARCHAR(64);

ALTER TABLE users ADD COLUMN IF NOT EXISTS moderator_password_hash VARCHAR(256);

CREATE UNIQUE INDEX IF NOT EXISTS ix_users_moderator_login ON users (moderator_login);


CREATE TABLE IF NOT EXISTS moderator_login_attempts (
	id UUID NOT NULL,
	login VARCHAR(64) NOT NULL,
	client_ip VARCHAR(45),
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id)
)

;

CREATE INDEX IF NOT EXISTS ix_moderator_login_attempts_client_ip ON moderator_login_attempts (client_ip);

CREATE INDEX IF NOT EXISTS ix_moderator_login_attempts_created_at ON moderator_login_attempts (created_at);

CREATE INDEX IF NOT EXISTS ix_moderator_login_attempts_login ON moderator_login_attempts (login);


CREATE TABLE IF NOT EXISTS venue_submissions (
	id UUID NOT NULL,
	submitted_by_id UUID NOT NULL,
	city_id VARCHAR(64) NOT NULL,
	name VARCHAR(160) NOT NULL,
	address VARCHAR(240) NOT NULL,
	geo_lat NUMERIC(9, 6) NOT NULL,
	geo_lng NUMERIC(9, 6) NOT NULL,
	sport_ids JSONB NOT NULL,
	surface VARCHAR(16) NOT NULL,
	has_lighting BOOLEAN NOT NULL,
	description TEXT NOT NULL,
	status VARCHAR(8) NOT NULL,
	reviewed_by_id UUID,
	reviewed_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_submission_coordinates CHECK (geo_lat BETWEEN -90 AND 90 AND geo_lng BETWEEN -180 AND 180),
	CONSTRAINT ck_submission_review CHECK ((status = 'pending' AND reviewed_at IS NULL AND reviewed_by_id IS NULL) OR (status IN ('approved', 'rejected') AND reviewed_at IS NOT NULL AND reviewed_by_id IS NOT NULL)),
	FOREIGN KEY(submitted_by_id) REFERENCES users (id) ON DELETE RESTRICT,
	FOREIGN KEY(city_id) REFERENCES cities (id) ON DELETE RESTRICT,
	FOREIGN KEY(reviewed_by_id) REFERENCES users (id) ON DELETE RESTRICT
)

;

CREATE INDEX IF NOT EXISTS ix_venue_submissions_city_id ON venue_submissions (city_id);

CREATE INDEX IF NOT EXISTS ix_venue_submissions_created_at ON venue_submissions (created_at);

CREATE INDEX IF NOT EXISTS ix_venue_submissions_status ON venue_submissions (status);

CREATE INDEX IF NOT EXISTS ix_venue_submissions_submitted_by_id ON venue_submissions (submitted_by_id);

COMMIT;
