from fastapi import APIRouter

from app.api import auth, bookings, catalog, email_auth, games, health, users

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(email_auth.router)
api_router.include_router(users.router)
api_router.include_router(catalog.router)
api_router.include_router(bookings.router)
api_router.include_router(games.router)
