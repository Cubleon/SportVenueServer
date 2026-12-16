-- Apply after migrations 001–010. Safe to repeat.
-- Registration stores a phone and an email without proof of ownership. Code and
-- call sign-in now only accept a contact that its owner verified. Existing
-- contacts start unverified: their owners sign in with a password and confirm
-- them (POST /auth/email/start or /auth/call/start with their access token).
DO $$
BEGIN
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS phone_verified_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
ALTER TABLE email_auth_challenges ADD COLUMN IF NOT EXISTS owner_user_id UUID;
ALTER TABLE phone_call_challenges ADD COLUMN IF NOT EXISTS owner_user_id UUID;
END $$;
