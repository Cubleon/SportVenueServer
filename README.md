# SportVenue Server

FastAPI backend for the SportVenue MVP: phone and email login, sports preferences, Moscow venue catalog, club accounts with published schedules, slot locks, bookings, and pickup games.

## Local Run

```bash
cp .env.example .env
```

For local development set `ENVIRONMENT=local` in `.env`. Set
`DEV_AUTH_ENABLED=true` to use developer sign-in, and set
`CORS_ORIGINS` to the web client's origin when it runs on a separate port.

```bash
docker compose up --build
```

API docs: `http://localhost:8000/docs` (served for `ENVIRONMENT=local`, `development`
or `dev`; set `API_DOCS_ENABLED=true` to serve them in other environments)

Health check: `GET http://localhost:8000/api/v1/health`

The API defaults to `ENVIRONMENT=production` with developer sign-in and
local test accounts disabled. Startup in every environment except `local`,
`development` and `dev` (staging, empty and unknown names included) requires a
custom random `JWT_SECRET`, and production startup also rejects wildcards in
`CORS_ORIGINS`. Set that variable to a
comma-separated list of allowed web origins. An empty value disables
cross-origin browser requests. Compose makes PostgreSQL available to the API
inside the Compose network. Use `docker compose exec db psql -U sportvenue` for
local database access.

## Main Flow

### Player registration and three sign-in methods

`POST /api/v1/auth/register` creates a player and returns the standard token pair
(201). Required JSON fields: `login`, `password`, `phone`, `email`, `name`,
`last_name`, `consent_accepted: true`, and `terms_accepted: true`.
`middle_name` is optional. The server records when both boxes were accepted
and the versions configured in `TERMS_VERSION` and `CONSENT_VERSION`. Login is
case-insensitive and uses 3–64 Latin letters, digits, dots, underscores or
hyphens. Passwords contain 8–1024 characters and are stored as salted hashes.
Phones normalize to Russian `+7` numbers and email uses the existing canonicalization.
Login is unique. A phone or email that another player has verified returns 409
without merging accounts. Registration does not prove ownership of the phone or
email, so a contact that is registered but not yet verified is released to the
newcomer (it is cleared from the older account), and both must verify it.
Reserved/issued role logins and extra privilege fields are rejected. Registration
attempts are limited per IP to five per minute and thirty per hour (429).

`POST /api/v1/auth/login` accepts `login` and `password`. Phone call and email
code sign-in require an active, explicitly registered player, both when starting
and confirming a challenge, whose phone or email is **verified**. Otherwise anyone
could register with another person's email and later receive that person's code
sign-in into an account whose password they hold. An unverified contact returns
403 `contact is not verified`. To verify it, the player signs in with the
password and calls `POST /auth/email/start` (or `/auth/call/start`) with their
`Authorization: Bearer` access token; completing that challenge with
`/auth/email/verify` (or `/auth/call/status`) marks the contact verified and
returns tokens as usual. `GET /me` shows `email_verified` and `phone_verified`.
Apply `migrations/011_contact_verification.sql` after 001–010 if
`AUTO_CREATE_TABLES=false`; contacts registered before it start unverified. Unknown contacts return 404 `registration required`
without calling the providers or creating users. All three methods issue tokens
for the same user ID; `GET /me` includes `login` and the registration identity,
never the password/hash. Account deletion clears both credentials and contacts.

`POST /api/v1/auth/logout` accepts `{"refresh_token": "…"}` and returns 204.
It revokes the supplied refresh token. The access token expires on its usual
schedule (`ACCESS_TOKEN_MINUTES`, 15 minutes by default).

Apply `migrations/009_player_registration.sql` after 001–008 if
`AUTO_CREATE_TABLES=false`. The migration is repeatable and never deletes data;
any requested database reset is a separate maintenance operation. For a clean
local database use `DEMO_CATALOG_ENABLED=false`: auto-seeding then supplies only
city/sports reference data and configured local service accounts.

### Developer login

In local development, `POST /api/v1/auth/dev` signs in with a dedicated,
persistent developer account and returns the usual access/refresh tokens.
It needs no phone, email, call provider, or SMTP configuration. Profile changes,
bookings, and preferences remain available on the next developer login.
This endpoint signs in players only. A request with `account_type: "club"`
returns 403; clubs use their issued login and password.

This endpoint is enabled only when `ENVIRONMENT` is `local`, `development`, or
`dev` and `DEV_AUTH_ENABLED=true` (the local default). Set
`DEV_AUTH_ENABLED=false` to disable it. All other environments, including
production, return HTTP 404 even if the flag is enabled. Run the development
API on a trusted development machine/network.

### SMTP for email login

Set `LOGIN_SMTP_HOST`, `LOGIN_SMTP_PORT`, `LOGIN_SMTP_USERNAME`, and
`LOGIN_SMTP_PASSWORD` for the Russian provider that will send login codes.
Port 465 uses implicit TLS. Other supported SMTP ports use STARTTLS.
Payment notifications use the separate `SMTP_*` settings.
Local development can reuse `SMTP_*` when `LOGIN_SMTP_HOST` is empty.

#### Legacy local SMTP setup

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
challenges return HTTP 400. Developer login is a separate local-only endpoint.

Sending is limited to once per minute and ten times per hour per mailbox,
plus five times per minute and thirty times per hour per client IP (HTTP 429).
Gmail dots, `+tags`, and `googlemail.com` share one identity and rate limit.
Failed SMTP sends return HTTP 503 and count towards the send limits,
while preserving the previous code. Successful resends invalidate old codes.
Provider responses and credentials are never forwarded to the app.

Players provide both phone and email during registration. Email verification
opens that existing account; it never creates a separate email-only user.
New users can skip sport selection after registration.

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
`"split"`. Both modes collect payment until an administrator confirms every
share. See [manual SBP payments](#manual-sbp-payments-pilot) for setup and APIs.

## Profile details

`GET /api/v1/me` and `PATCH /api/v1/me` include `name` (first name),
`last_name` (surname), and `middle_name` (optional patronymic). Each name
part is limited to 80 characters; surrounding and repeated whitespace is
removed. Omitted fields are preserved, while `null` or a blank string
clears the corresponding name part. Profile updates require authentication
and modify only the signed-in account.

`AUTO_CREATE_TABLES=true` adds the optional patronymic column to existing
databases without changing saved names. Otherwise apply the repeatable
migration before restarting the API:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/003_profile_middle_name.sql
```

The Flutter profile opens a form for surname, first name, and optional
patronymic. A successful save updates the profile immediately and is loaded
again when the session is restored.

## Club accounts and published availability

Clubs sign in only with credentials issued by an administrator:
`POST /api/v1/auth/club/login` with `{"login":"club-login","password":"..."}`
returns the usual access/refresh tokens. There is no public club registration.
Logins are normalized to lowercase and have 3–64 letters, digits, dots,
underscores, or hyphens. Passwords have 8–1024 characters and are stored only
as individually salted PBKDF2-SHA256 hashes. Password verification runs outside
the API event loop. Unknown usernames and incorrect passwords return the same
401 and run the same costly verification. Failed attempts are limited across
workers by login and IP (5/minute and 30/hour per login; 20/minute and 100/hour
per IP); throttled requests return 429 with `Retry-After`.

`GET /api/v1/me` returns `account_type: "club"` and optional `club_name`, never
the password hash. On first sign-in the client asks only for the club name;
`PATCH /api/v1/club/account` with `{"club_name":"Спорт Клуб"}` saves it.
Whitespace is normalized and the name must contain 2–160 characters. The name
belongs to the account, separately from public club locations and their names.
Players register with their identity and then use password, phone or email login.
`PATCH /me` cannot change the account type. Club phone/email starts and
verification of old club challenges are blocked, as is club `/auth/dev` access.
Existing club sessions remain valid.

Issue a club account on the server after applying migrations:

```bash
python -m app.cli.issue_club --login example-club
```

The command prompts twice for a hidden password. For automation,
`--password-stdin` reads one line from stdin; no password argument is accepted.
To issue credentials for an existing club account while preserving its owned
locations and schedule, add `--user-id ACCOUNT_UUID`. Existing credentials are
never overwritten by this command; duplicate usernames are rejected.

Local development (`ENVIRONMENT=local`, `development`, or `dev`) includes a
persistent test account with login **`club`** and password **`password`** when
`AUTO_SEED=true` and an explicit `LOCAL_TEST_CLUB_ENABLED=true`.
Its `club_name` starts empty so first sign-in opens club-name setup. Startup
never resets an existing password, club name, or other account data. Set
`LOCAL_TEST_CLUB_ENABLED=false` to skip this account. The seed is never enabled
in production, staging, or unknown environments, even if the flag is true;
use the administrator command to issue accounts there. A seeded account is
never removed, so startup outside `local`, `development` and `dev` refuses to
run while the database still holds the seeded `club` or `moderator` account.

A club account can manage its own catalogue through these endpoints:

- `GET /api/v1/club/clubs` and `POST /api/v1/club/clubs`.
- `PATCH /api/v1/club/clubs/{club_id}`.
- `GET /api/v1/club/venues`.
- `POST /api/v1/club/clubs/{club_id}/venues`.
- `PATCH /api/v1/club/venues/{venue_id}`.
- `GET` and `POST /api/v1/club/venues/{venue_id}/availability`.
- `DELETE /api/v1/club/venues/{venue_id}/availability/{window_id}`.

Create a club with `name`, `address`, `geo_lat`, `geo_lng`, and optionally
`city_id` (default `"moscow"`), `description`, and `cancellation_policy`.
The club immediately appears in the public `/clubs` catalogue and on the map.
Create its venues with `name`, `sport_ids`, `base_price_per_hour`,
`capacity_min`, `capacity_max`, and optional description/cancellation policy.
Capacities must be 1–30, maximum at least minimum, and prices positive.
Ownership is assigned from the signed-in account and cannot be reassigned by
request fields. Player accounts receive 403; another club's resources return 404.
Club accounts cannot create player bookings, locks, or games.

Owners can remove a public location with `DELETE /api/v1/club/clubs/{club_id}`
or a single venue with `DELETE /api/v1/club/venues/{venue_id}`. Success returns
204 with no body. Deleting a club archives its venues atomically; the issued
account and its saved name remain available. Archived items disappear from
the public catalogue/map and all owner management endpoints. Another owner's
item or an already deleted item returns 404, while player accounts receive 403.

Upcoming active bookings/games and live reservation locks prevent deletion
(409). Finished, cancelled, and expired records remain stored for history.
Reservation and management changes share a Club→Venue locking order, so a
booking or new child venue cannot race deletion. Existing booking details
remain readable. Signed-in players can request
`GET /api/v1/games?include_my_history=true` to include their own games at
archived locations; those records are excluded from anonymous discovery.

Apply the repeatable `migrations/006_club_deletion.sql` after earlier
migrations when automatic schema updates are disabled. Local
`AUTO_CREATE_TABLES=true` adds the archive columns automatically, preserving
existing and already archived rows.

Publish a window with timezone-aware `starts_at` and `ends_at`, for example
`{"starts_at":"2026-11-01T09:00:00+03:00","ends_at":"2026-11-01T18:00:00+03:00"}`.
Windows must start in the future, use 30-minute boundaries, and span at most
seven days. Overlapping windows return 409; adjacent windows are allowed.
Deleting a window that intersects an existing booking or active booking lock
returns 409 and preserves the schedule.

New club venues return `managed_schedule: true` and have no bookable time until
a window is published. Public `/venues/{id}/slots?day=YYYY-MM-DD` returns
30-minute start increments covered by the published windows, for the city's
local calendar day (Moscow by default). Durations are 60–240 minutes in 30-minute increments;
bookings may cross adjacent windows, but cannot cross a gap. Timestamps in the
response are UTC. Locks, direct bookings, and games all enforce the same
published availability. Venue row locks serialize new bookings and schedule
changes, including the first booking before any time-slot rows exist.
Existing demo venues retain `managed_schedule: false` and their earlier slot
behaviour. Existing accounts, clubs, venues, and bookings are preserved.

`AUTO_CREATE_TABLES=true` upgrades the local schema automatically. With it
disabled, apply all earlier migrations and repeatable migrations 004–006 before
deploying the new server:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/004_club_accounts.sql
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/005_club_credentials.sql
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/006_club_deletion.sql
```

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

- Rate limits are counted per client IP. Behind a reverse proxy, set
  `FORWARDED_ALLOW_IPS` to the proxy's address so Uvicorn reads the client IP
  from `X-Forwarded-For`; otherwise every client shares the proxy's IP and, for
  example, only five sign-in emails per minute leave for the whole service.
  Never use `*` while the API port is reachable without the proxy.
- `DEMO_CATALOG_ENABLED` defaults to true only for `ENVIRONMENT=local/dev`.
  Demo venues belong to no club and auto-confirm bookings, so keep them out of
  production.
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

Club integration tests cover ownership, issued club credentials, rejected phone/email/dev club access, schema upgrades,
Moscow calendar boundaries, published availability, actual bookings and games,
protected schedule removal, and simultaneous first bookings/publications.

Club credential tests verify salted hashes, dummy verification, generic errors,
login/IP rate limits, local seed idempotence, production seed exclusion,
club-name setup, administrator issuance, and repeatable credential migrations.

## Public venues and moderator accounts

The standard password form uses `POST /api/v1/auth/login` with `login` and
`password`. It accepts the local accounts `moderator` / `password` and
`admin` / `password`, as well as issued club credentials. The server determines
the role; the client does not request privileges. `admin` reuses the existing
developer identity and remains restricted to local/dev environments with
`DEV_AUTH_ENABLED=true`. Incorrect credentials return the same HTTP 401 error;
failed attempts are throttled using the existing password login limits.

Players submit **free public facilities**, independently of club locations:

- `POST /api/v1/venue-submissions` creates a pending submission (201).
- `GET /api/v1/venue-submissions` returns only the signed-in player's requests,
  including their current `pending`, `approved` or `rejected` status.
- `POST /api/v1/auth/moderator/login` accepts `login` and `password` and returns
  the standard token pair. `/me` returns `account_type: "moderator"`.
- `GET /api/v1/moderator/venue-submissions` returns the pending queue, oldest first.
- `POST /api/v1/moderator/venue-submissions/{id}/approve` publishes the facility.
- `POST /api/v1/moderator/venue-submissions/{id}/reject` rejects the request.

A submission requires `name`, `address`, `geo_lat`, `geo_lng`, `sport_ids`
(1–6), `surface`, `has_lighting`, and `is_public: true`. `city_id` defaults to
`moscow`; `description` is optional. Surfaces are `asphalt`, `rubber`,
`artificial_grass`, `grass`, `sand`, or `other`. Coordinates and text lengths
are validated; unknown cities/sports and club, price, author or status fields
are rejected. Author, initial status and review metadata are assigned by the
server. Club and moderator accounts cannot submit facilities; players and
clubs cannot read the moderator queue or issue decisions (403).

Approval changes the request status atomically under a row lock, recording
the moderator and review time. Already reviewed requests return 409, including
concurrent conflicting decisions. Only approved rows are serialized into
`GET /venues` and `GET /venues/{id}`, using stable `public-<uuidhex>` IDs and
`venue_kind: "public"`. City, sport and text search include these facilities.
Public responses omit submission author and review metadata. No club is
created; `/clubs` remains the club catalogue. Public facilities have a zero
price and cannot create paid bookings, holds or games through club APIs.

Moderator credentials use the same salted password hashing, constant-cost
unknown-account verification, IP/login throttling and access/refresh tokens
as clubs. Separate credential columns and attempt records isolate the roles.
Phone, email and developer login cannot create moderator accounts, and profile
updates cannot change a role.

The persistent local test account is **`moderator` / `password`**. It is created
at startup only with `AUTO_SEED=true`, `LOCAL_TEST_MODERATOR_ENABLED=true` and
`ENVIRONMENT=local`, `development` or `dev`. Defaults enable it locally. Seed
reruns preserve existing passwords and identities. It is never seeded in
production, staging or unknown environments. Production moderator accounts
must be provisioned by an administrator with individually hashed credentials.

With `AUTO_CREATE_TABLES=true`, startup creates the submission/attempt tables,
adds moderator credentials and widens the account role columns. Existing
users, clubs and bookings are preserved. Otherwise apply this repeatable
migration after migrations 001–006 and restart the API:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/007_venue_moderation.sql
```

`tests/test_venue_moderation.py` covers local credentials, seed idempotence,
refresh, throttling, role restrictions, input validation, private history,
publication, rejection, concurrent decisions and repeatable schema upgrades.
Run with `TEST_DATABASE_URL` set to an isolated PostgreSQL database.

## Manual SBP payments pilot

Paid reservations now start as `collecting_shares`, including `payment_mode: full`.
Joining a reservation never proves payment. The player claims a bank transfer;
only an account with `is_payment_admin: true` can confirm it. Club and moderator
roles do not grant that permission. `PATCH /me` cannot grant payment access.

### Upgrade and configuration

Stop the API and apply migrations 001–007, then the repeatable upgrade:

```bash
docker compose exec -T db psql -U sportvenue -d sportvenue \
  < migrations/008_payments_pilot.sql
docker compose up --build -d api
```

Local `AUTO_CREATE_TABLES=true` applies the same migration at startup. Existing
users, catalogues and booking history remain stored. Old `joined` shares become
`unpaid`: the upgrade never assumes that real money arrived. Future legacy
bookings resume collection, missing places receive open shares, and their
amounts are reconciled to the frozen booking total. Review these bookings before
upgrading an active service. No bank operation is performed by the migration.

Configure the server, then restart the API:

```dotenv
PAYMENT_SBP_LINK=https://qr.nspk.ru/YOUR_REAL_BANK_LINK
PAYMENT_QR_PAYLOAD=https://qr.nspk.ru/YOUR_REAL_BANK_LINK
PAYMENT_RECIPIENT_NAME=ИП Получатель
PAYMENT_BANK_NAME=Название банка
PAYMENT_ADMIN_EMAIL=payments@example.ru
PUBLIC_APP_URL=https://your-app.example.ru
PAYMENT_WORKER_ENABLED=true
```

Keep the four bank fields empty until real requisites exist. Authenticated
`GET /api/v1/payment-info` then returns `method: "test"` and string fields the
Flutter client can read. Complete bank configuration switches to `sbp_static`.
The backend records manual confirmations and refunds; the administrator makes
and verifies the actual bank transfers. Dynamic bank QR integration is deferred.

`PAYMENT_ADMIN_EMAIL` uses the existing authenticated Gmail SMTP settings.
The worker checks deadlines and pending email events immediately at startup,
then every minute. At least one API process must run with the worker enabled.
Multiple workers serialize booking changes with database locks. The old
`SPLIT_COLLECTION_HOURS` setting is no longer used by the payment pilot.

### Administrator and test access

Grant access to an existing user on the server:

```bash
python -m app.cli.payment_admin --user-id USER_UUID
# Revoke it when needed:
python -m app.cli.payment_admin --user-id USER_UUID --revoke
```

For local testing, `POST /api/v1/auth/dev` returns player access without a call
or email. `POST /api/v1/auth/dev/payment-admin` signs in a separate persistent
payment administrator. Both return the normal access/refresh token pair and
are available only in local/dev environments with `DEV_AUTH_ENABLED=true`;
production, staging and unknown environments return 404. `GET /me` exposes
`is_payment_admin`. Neither developer account is recreated after deletion.
The existing seed supplies five demo clubs and upcoming slots. The local API
root is `http://localhost:8000/api/v1` (`http://10.0.2.2:8000/api/v1` for Android
emulator). Public hosting, HTTPS and store-review credentials must be configured
for the actual deployment; developer endpoints remain disabled there.

### Payment lifecycle and API

A split booking has one current share per place. A full booking has one share
for the organizer's entire amount. Shares begin `open`, except the organizer's
`unpaid` share. For new bookings the organizer gets the entire remainder.
A 1,700 ₽ booking for three players splits into 568, 566, and 566 ₽.
Prices stay frozen. Codes use `SV-` plus four digits, expanding to five when
needed; the database prevents duplicates. Codes are never reused, including
refunded and older shares. Only the share owner, booking organizer and payment
administrator see a code; other signed-in readers receive `null`.

Player endpoints return the complete booking:

| Endpoint | Behavior |
| --- | --- |
| `GET /bookings/{id}` | Available to the organizer, booking participants and readers with a valid `?invite_token=…` |
| `POST /bookings/{id}/shares` | Requires player sign-in and `{"invite_token":"…"}`; approval games create a pending request |
| `POST /bookings/{id}/shares/{share_id}/claim` | `unpaid`/`not_found` → `pending_confirmation`; optional `payer_name` |
| `POST /bookings/{id}/shares/{share_id}/release` | Release an unpaid/not-found place; organizer cancels the entire booking |
| `POST /bookings/{id}/cancel` | Organizer cancels and creates required refunds atomically |

Booking responses include `invite_token` for the organizer. The game list
and detail return the game `invite_token` for the organizer. A game invitation
also works for the booking attached to that game.

Administrator endpoints return a queue row with the player, amount, code,
payer name, note, venue, starts_at and booking deadline:

| Endpoint | Behavior |
| --- | --- |
| `GET /admin/shares?status=pending_confirmation` | Pending transfers, nearest deadline first |
| `POST /admin/shares/{id}/confirm` | `pending_confirmation`/`not_found`/`unpaid` → `paid` |
| `POST /admin/shares/{id}/reject` | `pending_confirmation` → `not_found`; optional `note` visible to player |
| `GET /admin/shares?status=refund_due` | Oldest shares requiring refunds |
| `POST /admin/shares/{id}/refunded` | `refund_due` → `refunded`; optional `note` |

Every share transition has an `audit_logs` entry with the actor, timestamp,
share ID, prior/new status and note. Repeated claims while pending, confirmations
while paid, completed refund acknowledgements and cancellations are idempotent.
A new claim after rejection creates a new event. The compatibility field
`is_paid` is true only for `paid`.

`deadline_at = starts_at - 2 hours`. Claims, joins and approvals stop at the
deadline. New managed bookings require both paid shares and club confirmation.
At the payment deadline,
any open/unpaid/not-found share expires the booking. If every remaining share
is pending confirmation, the booking becomes `awaiting_confirmation`; a rejected
claim expires it, and an administrator may finish confirming until one hour
before the start. At that hard stop it expires with refunds. Expiry and manual
cancellation release the slot and move both paid and pending shares to
`refund_due`. Repeating cancellation cannot release a slot reused by another
booking.

Apply `migrations/010_booking_terms.sql` after 009 where
`AUTO_CREATE_TABLES=false`. Existing bookings keep their prices, shares, and
confirmation workflow. New bookings snapshot `free_cancel_until` from the club's
`free_cancel_hours` (2, 24, or 48, default 24) and the response deadline from
`confirmation_cutoff_minutes` (default 60 minutes before start). In the
club dashboard, the owner can confirm or decline the time under
«Бронирования клуба». Rejection and timeout cancel the booking and queue full
refunds. Seeded demo venues without a club account simulate club confirmation.

| Endpoint | Behavior |
| --- | --- |
| `PATCH /me` with `show_public_profile` | Controls whether other players see the name and initial in bookings and games. Changes are timestamped in `audit_logs`. |
| `GET /club/bookings` and `POST /club/bookings/{id}/decision` | Only the owning club sees and decides its pending bookings. |
| `POST /bookings/{id}/shares/{share_id}/refuse` | Before the start, a paid participant can free their place and track the old share under `my_refunds`. The usual payment deadline applies to replacements. |
| `GET /club/refund-expenses` and `POST /club/bookings/{id}/shares/{share_id}/expenses` | The owning club reports the actual cost attributable to a share in whole rubles. |

During the free cancellation period, refusal returns the full amount.
After the cutoff, the refund may be reduced by the participant's share of
reported club costs. When the organizer cancels a confirmed booking late,
other participants receive full refunds and only the organizer's share can
be reduced. The club has until the same Moscow time on the next working day
to report costs. The default calendar is Monday to Friday. Set
`CLUB_NON_WORKING_DATES` and `CLUB_WORKING_DATES` to comma-separated ISO
dates for holidays and working weekends; a date in both lists is rejected at
startup. If there is no report by then, the worker sets the full
refund amount. The payments administrator records the transfer based on
`refund_amount`.

Build the Flutter client with `--dart-define=CONSENT_DOCUMENT_URL=...` to
link the published consent text from registration. The offer link defaults
to `https://mestosport.ru/terms` and can be set with `TERMS_DOCUMENT_URL`.

Managed club schedules use actual UTC instants. Legacy demo venues encode
Moscow wall time with a UTC suffix. Deadlines remain in the same system as
their stored start; the worker uses the matching clock. Queue responses include
`venue.managed_schedule`, and the Flutter parser uses it for Moscow display.
No historical timestamps are shifted by the upgrade.

### Games, notifications and account deletion

`POST /games` accepts `payment: shares` (default) or `organizer`; `free` returns
422. Booking, shares, organizer and game are created in one transaction.
Optional `level`, `format` and `description` are accepted. Responses add
`payment`, `booking_id`, `deadline_at` and the reader's `my_share`. Organizer-paid
games charge no participant and return `price_per_person: 0` to the client.

Joining through either game or booking links updates participation in the same
transaction. Approval requests use `status: pending`, take no share and consume
no capacity. Approve/reject paths accept the participant's **user ID** (legacy
participant row IDs also work). Only the organizer can decide. Rejected and
withdrawn requests disappear from responses. `POST /games/{id}/leave` withdraws
a pending request or releases an unpaid share; pending/paid transfers block
leaving with 409. Organizers cancel the booking instead. Gender restrictions
apply only to entry and approval, with a readable Russian 409; discovery stays
visible. Default discovery hides cancelled/expired games; the existing explicit
`include_my_history=true` option retains the reader's history. Signed-in readers
can still open cancelled games directly. Editing games is deferred.

`GET /notifications` returns the reader's newest 50 notifications;
`POST /notifications/read-all` marks only that reader's notices. Events include
requests and decisions, game/booking cancellation, payment confirmations,
refunds and one reminder four hours before the payment deadline. Event keys
prevent duplicate notices across workers. Lock-screen push is deferred.

Administrator email events are saved in the same transaction as a claim,
confirmation, expiry or cancellation with refunds. Delivery failures are logged
without rolling back payments. Each event gets at most one SMTP attempt, even
across restarts/workers; `attempted_at`/`sent_at` distinguish failed attempts.
An interrupted process between recording an attempt and SMTP delivery can lose
that email; payment status and the administrator queue remain authoritative.
Messages include Moscow time and `PUBLIC_APP_URL/#/admin/payments`. Unconfigured
email waits in the event table until an administrator address is configured.

`DELETE /me` returns 204 for player accounts. It cancels upcoming organized
bookings, frees unpaid places elsewhere, marks paid/pending places for refund,
removes active holds, anonymizes profile and payer fields, removes login
challenges and revokes refresh tokens. Existing access tokens stop working.
Pseudonymous share rows and audit records remain for accounting. Account locks
serialize deletion against in-flight joins, claims and profile writes.
Club and moderator account removal remains an operation for support.

### Verification

Run all backend tests against a dedicated PostgreSQL database:

```bash
TEST_DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@localhost:5432/sportvenue_test \
  .venv/bin/python -m unittest discover -s tests -v
```

Tests create isolated schemas and never send real bank transfers, email or
phone calls. `tests/test_payments.py` covers amounts, code privacy, role checks,
claims and audit records, repeated/concurrent actions, deadline/grace expiry,
refunds, slot reuse, game requests, notifications, deletion races, local admin
access, email failures and repeatable legacy/startup migrations.
