-- Apply before deployment if AUTO_CREATE_TABLES=false. Safe to repeat.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS middle_name VARCHAR(80);
COMMIT;
