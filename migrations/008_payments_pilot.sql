-- Repeatable upgrade. Existing transfers are never assumed to be paid.
-- Apply after 001-007, with the API stopped, before deploying the payment pilot.
DO $payment_upgrade$
DECLARE
    b RECORD;
    s RECORD;
    share_count INTEGER;
    existing_count INTEGER;
    next_code INTEGER := 0;
    candidate TEXT;
BEGIN
    ALTER TABLE users ADD COLUMN IF NOT EXISTS is_payment_admin BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
    ALTER TABLE bookings ALTER COLUMN status TYPE VARCHAR(32);
    ALTER TABLE bookings ADD COLUMN IF NOT EXISTS deadline_at TIMESTAMPTZ;
    ALTER TABLE booking_shares ALTER COLUMN status TYPE VARCHAR(32);
    ALTER TABLE booking_shares ALTER COLUMN user_id DROP NOT NULL;
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS position INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS code VARCHAR(8);
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS payer_name VARCHAR(160);
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS note VARCHAR(1000);
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ;
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS confirmed_at TIMESTAMPTZ;
    ALTER TABLE booking_shares ADD COLUMN IF NOT EXISTS refunded_at TIMESTAMPTZ;
    ALTER TABLE games ADD COLUMN IF NOT EXISTS level VARCHAR(160);
    ALTER TABLE games ADD COLUMN IF NOT EXISTS format VARCHAR(160);
    ALTER TABLE games ADD COLUMN IF NOT EXISTS description VARCHAR(5000);
    UPDATE game_participants SET status = 'pending' WHERE status = 'pending_approval';
    UPDATE booking_shares SET status = CASE WHEN user_id IS NULL THEN 'open' ELSE 'unpaid' END
        WHERE status IN ('joined', 'cancelled');

    FOR b IN SELECT bookings.*, time_slots.starts_at, venues.managed_schedule
        FROM bookings JOIN time_slots ON time_slots.id = bookings.time_slot_id
        JOIN venues ON venues.id = bookings.venue_id WHERE bookings.deadline_at IS NULL
    LOOP
        share_count := CASE WHEN b.payment_mode = 'full' THEN 1 ELSE b.players_count END;
        SELECT count(*) INTO existing_count FROM booking_shares WHERE booking_id = b.id;
        IF existing_count > share_count THEN
            RAISE EXCEPTION 'Booking % has more shares than places; review before migrating', b.id;
        END IF;
        UPDATE booking_shares SET position = ranked.position FROM (
            SELECT id, (row_number() OVER (ORDER BY (user_id = b.organizer_id) DESC, created_at, id) - 1)::INTEGER AS position
            FROM booking_shares WHERE booking_id = b.id
        ) ranked WHERE booking_shares.id = ranked.id;
        FOR i IN existing_count..share_count - 1 LOOP
            INSERT INTO booking_shares(id, booking_id, user_id, amount, status, position, created_at)
                VALUES(gen_random_uuid(), b.id, NULL, 1, 'open', i, now());
        END LOOP;
        UPDATE booking_shares SET amount = b.total_price / share_count
            + CASE WHEN position < b.total_price % share_count THEN 1 ELSE 0 END WHERE booking_id = b.id;
        UPDATE bookings SET deadline_at = b.starts_at - INTERVAL '2 hours',
            status = CASE WHEN b.status IN ('confirmed', 'collecting_shares')
                AND b.starts_at > now() + CASE WHEN b.managed_schedule THEN INTERVAL '0 hours' ELSE INTERVAL '3 hours' END
                THEN 'collecting_shares' ELSE b.status END,
            expires_at = CASE WHEN b.status IN ('confirmed', 'collecting_shares')
                THEN b.starts_at - INTERVAL '2 hours' ELSE NULL END
            WHERE id = b.id;
    END LOOP;
    FOR s IN SELECT id FROM booking_shares WHERE code IS NULL ORDER BY created_at, id LOOP
        LOOP
            IF next_code >= 100000 THEN RAISE EXCEPTION 'Payment code pool exhausted'; END IF;
            candidate := 'SV-' || lpad(next_code::TEXT, CASE WHEN next_code < 10000 THEN 4 ELSE 5 END, '0');
            next_code := next_code + 1;
            EXIT WHEN NOT EXISTS(SELECT 1 FROM booking_shares WHERE code = candidate);
        END LOOP;
        UPDATE booking_shares SET code = candidate WHERE id = s.id;
    END LOOP;
    ALTER TABLE bookings ALTER COLUMN deadline_at SET NOT NULL;
    ALTER TABLE booking_shares ALTER COLUMN code SET NOT NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS uq_booking_share_code ON booking_shares(code);
    IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid = 'booking_shares'::regclass AND conname = 'ck_share_owner') THEN
        ALTER TABLE booking_shares ADD CONSTRAINT ck_share_owner CHECK
            ((status = 'open' AND user_id IS NULL) OR (status <> 'open' AND user_id IS NOT NULL));
    END IF;
    CREATE TABLE IF NOT EXISTS notifications (
        id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        event_key VARCHAR(200) NOT NULL UNIQUE, type VARCHAR(40) NOT NULL,
        title VARCHAR(160) NOT NULL, body TEXT NOT NULL,
        booking_id UUID REFERENCES bookings(id) ON DELETE CASCADE,
        game_id UUID REFERENCES games(id) ON DELETE CASCADE,
        created_at TIMESTAMPTZ NOT NULL, read_at TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS ix_notifications_user_id ON notifications(user_id);
    CREATE TABLE IF NOT EXISTS payment_email_events (
        id UUID PRIMARY KEY, booking_id UUID NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        share_id UUID REFERENCES booking_shares(id) ON DELETE SET NULL,
        event_type VARCHAR(40) NOT NULL, created_at TIMESTAMPTZ NOT NULL,
        attempted_at TIMESTAMPTZ, sent_at TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS ix_payment_email_events_booking_id ON payment_email_events(booking_id);
    CREATE INDEX IF NOT EXISTS ix_payment_email_events_attempted_at ON payment_email_events(attempted_at);
END
$payment_upgrade$;
