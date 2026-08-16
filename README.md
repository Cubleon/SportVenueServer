# SportVenue Server

FastAPI backend for the SportVenue MVP: phone login, sports preferences, Moscow venue catalog, slot locks, bookings, and pickup games.

## Local Run

```bash
cp .env.example .env
docker compose up --build
```

API docs: `http://localhost:8000/docs`

Health check: `GET http://localhost:8000/api/v1/health`

## Main Flow

1. `POST /api/v1/auth/call/start` with the phone and consent flag
2. Enter the last four digits of the incoming caller number and send them to
   `POST /api/v1/auth/call/verify`
3. Use the returned `Authorization: Bearer <access_token>`
4. `GET /api/v1/sports`
4. `GET /api/v1/venues?sport_id=football`
5. `GET /api/v1/venues/{venue_id}/slots?duration_minutes=90`
6. `POST /api/v1/venues/{venue_id}/locks`
7. `POST /api/v1/bookings` or `POST /api/v1/games`

Bookings accept `payment_mode: "split" | "full"`. The field defaults to
`"split"` for backward compatibility. A full payment immediately confirms the
booking; a split payment collects participant shares.

## Flutter client

From `SportVenueApp/sport_venue_app`:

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
- Phone login uses SMS.RU code calls. Set `SMS_RU_API_ID` only in `.env` or the
  deployment secret store. Challenges expire after five minutes, are
  single-use, and allow at most five attempts by default.
- `AUTO_CREATE_TABLES=true` is intended for local MVP development. Replace it with Alembic migrations before production.
- Slot protection is DB-backed: the API creates short-lived locks and uses row locks during booking and game transitions. Redis can be added later for distributed lock speed without changing the public API.
