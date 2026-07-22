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

1. `POST /api/v1/auth/login`
2. Use `Authorization: Bearer <access_token>`
3. `GET /api/v1/sports`
4. `GET /api/v1/venues?sport_id=football`
5. `GET /api/v1/venues/{venue_id}/slots?duration_minutes=90`
6. `POST /api/v1/venues/{venue_id}/locks`
7. `POST /api/v1/bookings` or `POST /api/v1/games`

## Notes

- The service uses Postgres through async SQLAlchemy.
- `AUTO_CREATE_TABLES=true` is intended for local MVP development. Replace it with Alembic migrations before production.
- Slot protection is DB-backed: the API creates short-lived locks and uses row locks during booking and game transitions. Redis can be added later for distributed lock speed without changing the public API.
