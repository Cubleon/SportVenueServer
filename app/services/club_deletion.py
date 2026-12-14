"""Conflict checks for archiving catalogue items under Club/Venue row locks."""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import utcnow
from app.domain.enums import BookingStatus, GameStatus
from app.models import Booking, Game, SlotLock, TimeSlot


async def ensure_can_archive(session: AsyncSession, venue_ids: list[str]) -> None:
    if not venue_ids:
        return
    now = utcnow()
    booking = await session.scalar(select(Booking.id).join(Booking.time_slot).where(
        Booking.venue_id.in_(venue_ids), TimeSlot.ends_at > now,
        Booking.status.not_in([BookingStatus.cancelled, BookingStatus.expired]),
    ).limit(1))
    if booking is not None:
        raise HTTPException(status_code=409, detail="club or venue has upcoming bookings")
    game = await session.scalar(select(Game.id).join(Game.booking).join(Booking.time_slot).where(
        Booking.venue_id.in_(venue_ids), TimeSlot.ends_at > now,
        Game.status.not_in([GameStatus.cancelled, GameStatus.finished]),
    ).limit(1))
    if game is not None:
        raise HTTPException(status_code=409, detail="club or venue has upcoming games")
    lock = await session.scalar(select(SlotLock.id).join(SlotLock.time_slot).where(
        TimeSlot.venue_id.in_(venue_ids), TimeSlot.ends_at > now,
        SlotLock.expires_at > now, SlotLock.released_at.is_(None),
    ).limit(1))
    if lock is not None:
        raise HTTPException(status_code=409, detail="club or venue has active booking locks")
