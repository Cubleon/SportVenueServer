from fastapi import APIRouter

from app.api import moderator_auth, password_auth, venue_submissions
from app.api import payments, notifications
from app.api import auth, bookings, catalog, club, club_auth, email_auth, games, health, users

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(password_auth.router)
api_router.include_router(email_auth.router)
api_router.include_router(users.router)
api_router.include_router(catalog.router)
api_router.include_router(bookings.router)
api_router.include_router(games.router)
api_router.include_router(club.router)
api_router.include_router(club_auth.router)
api_router.include_router(moderator_auth.router)
api_router.include_router(venue_submissions.router)
api_router.include_router(payments.router)
api_router.include_router(notifications.router)
