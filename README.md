# SportVenue Server

FastAPI backend for the SportVenue MVP: phone and email login, sports preferences, Moscow venue catalog, slot locks, bookings, and pickup games.

## Local Run

```bash
cp .env.example .env
docker compose up --build
```

API docs: `http://localhost:8000/docs`

Health check: `GET http://localhost:8000/api/v1/health`

## Main Flow

### Email login through Gmail SMTP

Configure `.env` on the server:

```dotenv
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-sender@gmail.com
SMTP_PASSWORD=your-google-app-password
SMTP_FROM_NAME=SportVenue
EMAIL_CHALLENGE_MINUTES=5
EMAIL_CHALLENGE_MAX_ATTEMPTS=5
```

Enable 2-Step Verification on the sender's Google account and generate an
[app password](https://support.google.com/accounts/answer/185833?hl=en).
Use that password as `SMTP_PASSWORD`; its displayed spaces are removed
before authentication. The configured sender is the authenticated Gmail
account, with `SMTP_FROM_NAME` as its display name. A custom domain is not
required. Recipients can use Gmail or another email provider.

The local credentials are stored only in the ignored `.env`, with file access
limited to its owner. Keep passwords out of the client, source code, and
`.env.example`. Gmail uses [authenticated SMTP with STARTTLS on port 587](https://support.google.com/mail/answer/7104828?hl=en).
Port 465 is also supported with implicit TLS. Certificate validation is always
on, and credentials are sent only over the encrypted connection. Both HTML
and plain-text versions of the Russian login message are sent. SMTP runs in
a worker thread so it does not block the API event loop. The TLS trust bundle
comes from `certifi`, which is explicitly included in `requirements.txt`.

1. `POST /api/v1/auth/email/start` with
   `{"email": "user@gmail.com", "consent_accepted": true}`.
   HTTP 201 returns `challenge_id`, `expires_at`, and `resend_available_at`.
   The six-digit code is sent only by email; Gmail and other valid email
   addresses work. The response never includes the code or SMTP message ID.
2. `POST /api/v1/auth/email/verify` with
   `{"challenge_id": "<UUID>", "code": "012345"}`.
   Codes must be strings of exactly six ASCII digits. Success returns the
   existing `TokenPair` format (`access_token`, `refresh_token`, `token_type`,
   `expires_at`). These tokens work with `/auth/refresh` and all existing APIs.

Codes are cryptographically generated, stored as challenge-bound HMACs, and
accepted only once under database locks. They expire after five minutes by
default (HTTP 410). Wrong codes return HTTP 400; the fifth wrong guess consumes
the challenge and returns HTTP 429. Unknown, replaced, consumed, and unsent
challenges return HTTP 400. No demo login is available.

Sending is limited to once per minute and ten times per hour per mailbox,
plus five times per minute and thirty times per hour per client IP (HTTP 429).
Gmail dots, `+tags`, and `googlemail.com` share one identity and rate limit.
Failed SMTP sends return HTTP 503 and count towards the send limits,
while preserving the previous code. Successful resends invalidate old codes.
Provider responses and credentials are never forwarded to the app.

Email accounts have an optional phone. `/me` includes the verified `email`.
Existing email accounts are reused; phone and email accounts remain separate
unless both identifiers are already attached to the same database user.
New users can skip sport selection during onboarding.

With `AUTO_CREATE_TABLES=true`, the local schema upgrade runs automatically.
It also adds the delivery marker to email challenge tables from older
deployments, preserving their existing rows.
Otherwise apply the repeatable migration before deploying:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/002_email_auth.sql
```

Restart the API after changing the environment:
`docker compose up --build -d api`. For running Uvicorn without Docker, load
the environment explicitly: `uvicorn app.main:app --env-file .env --reload`.

### Phone login

1. `POST /api/v1/auth/call/start` with `phone` and `consent_accepted: true`.
   The server calls SMS.ru `callcheck/add` and returns `challenge_id`,
   `expires_at`, `call_phone` (international format), and `call_phone_pretty`.
2. Call `call_phone` **from the phone entered in step 1**. SMS.ru drops the call
   to confirm ownership. No incoming call or code entry is involved.
3. Poll `POST /api/v1/auth/call/status` with `{"challenge_id": "<UUID>"}`
   every three seconds while the app is active. It returns `status: "pending"`
   or `"expired"` with `tokens: null`, or `status: "confirmed"` with a `tokens`
   object containing `access_token`, `refresh_token`, `token_type`, and
   `expires_at`. Use `Authorization: Bearer <access_token>` for subsequent calls.
4. `GET /api/v1/sports`
5. `GET /api/v1/venues?sport_id=football`
6. `GET /api/v1/venues/{venue_id}/slots?duration_minutes=90`
7. `POST /api/v1/venues/{venue_id}/locks`
8. `POST /api/v1/bookings` or `POST /api/v1/games`

Call authentication follows [SMS.ru's user-initiated call API](https://sms.ru/docs/api/api_group_call/call).
The provider `check_id` stays on the server; only the random application
challenge ID is sent to the client. Confirmation is single-use and protected
by a database row lock. Unknown or consumed challenges return HTTP 400;
provider failures return HTTP 502 and can be retried. Starting checks for the
same phone is limited to once per minute (HTTP 429); a successful restart
invalidates the previous challenge. Provider status codes 400, 401, and 402
map to pending, confirmed, and expired respectively.

The server sends a public client IP when available. Behind a reverse proxy,
configure Uvicorn's trusted proxy addresses so `request.client` is the actual
client address; do not trust forwarded headers from arbitrary clients.

## Upgrade from code calls

Deploy the backend and frontend together: `/auth/call/verify` has been removed.
Existing signed-in sessions continue to use the same access/refresh tokens.
The new `phone_call_challenges` table keeps old code challenges unusable.
`AUTO_CREATE_TABLES=true` creates this table automatically. Otherwise apply
`migrations/001_phone_call_challenges.sql` before deploying, for example:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/001_phone_call_challenges.sql
```

This migration is repeatable and leaves the old `phone_auth_challenges` table
untouched. `PHONE_CHALLENGE_MINUTES` defaults to 5 and is bounded to 1–5 minutes
to match the provider's limit. `PHONE_CHALLENGE_MAX_ATTEMPTS` is no longer used.

Bookings accept `payment_mode: "split" | "full"`. The field defaults to
`"split"` for backward compatibility. A full payment immediately confirms the
booking; a split payment collects participant shares.

## Flutter client

From `SportVenueApp`:

```bash
flutter pub get
flutter run
```

The client uses `localhost:8000` on iOS, web, and desktop, and `10.0.2.2:8000`
on the Android emulator. Override the complete API root when needed:

```bash
flutter run \
  --dart-define=API_BASE_URL=http://YOUR-DEVELOPMENT-MACHINE-IP:8000/api/v1
```

## Notes

- The service uses Postgres through async SQLAlchemy.
- Phone login uses SMS.ru call checks. Set `SMS_RU_API_ID` only in `.env` or the
  deployment secret store. No webhook configuration is needed for this polling
  integration. Pending status checks do not consume the challenge.
- `AUTO_CREATE_TABLES=true` is intended for local MVP development. Replace it with Alembic migrations before production.
- Slot protection is DB-backed: the API creates short-lived locks and uses row locks during booking and game transitions. Redis can be added later for distributed lock speed without changing the public API.

## Verification

Install `requirements.txt` in a virtual environment, then run
`python -m unittest discover -s tests -v`. Provider tests use mocked HTTP calls
and never send real calls. Database tests require `TEST_DATABASE_URL` pointing
to a dedicated Postgres test database, using a `postgresql+asyncpg://` URL.
They create and remove a unique schema per test and verify the migration,
expiry, restarts, token issuance, and concurrent request protection.
SMTP transport tests mock the mail connection and never send emails. Email
database tests also verify the migration, hashing, attempts, send limits,
failed deliveries, account reuse, session refresh, and simultaneous
confirmation. Manual delivery checks must use an actual inbox you control.
