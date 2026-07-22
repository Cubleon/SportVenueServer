from datetime import date, datetime, time, timedelta, timezone
import math

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.security import utcnow
from app.domain.enums import SlotStatus
from app.models import SlotLock, TimeSlot, Venue


def normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def slot_bounds(starts_at: datetime, duration_minutes: int) -> tuple[datetime, datetime]:
    start = normalize_datetime(starts_at)
    return start, start + timedelta(minutes=duration_minutes)


def price_for_duration(venue: Venue, duration_minutes: int) -> int:
    return math.ceil(venue.base_price_per_hour * duration_minutes / 60)


async def cleanup_expired_locks(session: AsyncSession) -> None:
    await session.execute(
        delete(SlotLock).where(
            SlotLock.expires_at <= utcnow(),
            SlotLock.released_at.is_(None),
        )
    )


async def get_venue_or_404(session: AsyncSession, venue_id: str) -> Venue:
    venue = await session.scalar(
        select(Venue)
        .options(selectinload(Venue.club), selectinload(Venue.sports))
        .where(Venue.id == venue_id)
    )
    if venue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="venue not found")
    return venue


async def overlapping_slots(
    session: AsyncSession,
    *,
    venue_id: str,
    starts_at: datetime,
    ends_at: datetime,
    for_update: bool = False,
) -> list[TimeSlot]:
    statement = select(TimeSlot).where(
        TimeSlot.venue_id == venue_id,
        TimeSlot.starts_at < ends_at,
        TimeSlot.ends_at > starts_at,
    )
    if for_update:
        statement = statement.with_for_update()
    return list(await session.scalars(statement))


async def active_locks_for_slots(session: AsyncSession, slot_ids: list) -> list[SlotLock]:
    if not slot_ids:
        return []
    return list(
        await session.scalars(
            select(SlotLock).where(
                SlotLock.time_slot_id.in_(slot_ids),
                SlotLock.expires_at > utcnow(),
                SlotLock.released_at.is_(None),
            )
        )
    )


async def get_or_create_exact_slot(
    session: AsyncSession,
    *,
    venue: Venue,
    starts_at: datetime,
    ends_at: datetime,
) -> TimeSlot:
    slot = await session.scalar(
        select(TimeSlot).where(
            TimeSlot.venue_id == venue.id,
            TimeSlot.starts_at == starts_at,
            TimeSlot.ends_at == ends_at,
        )
    )
    if slot is not None:
        return slot
    slot = TimeSlot(
        venue_id=venue.id,
        starts_at=starts_at,
        ends_at=ends_at,
        price=price_for_duration(venue, int((ends_at - starts_at).total_seconds() // 60)),
        status=SlotStatus.free,
    )
    session.add(slot)
    await session.flush()
    slot.venue = venue
    return slot


async def ensure_slot_available(
    session: AsyncSession,
    *,
    venue: Venue,
    starts_at: datetime,
    duration_minutes: int,
    user_id=None,
) -> TimeSlot:
    await cleanup_expired_locks(session)
    start, end = slot_bounds(starts_at, duration_minutes)
    overlaps = await overlapping_slots(
        session,
        venue_id=venue.id,
        starts_at=start,
        ends_at=end,
        for_update=True,
    )
    unavailable = [slot for slot in overlaps if slot.status in {SlotStatus.booked, SlotStatus.blocked}]
    if unavailable:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="slot is unavailable")

    locks = await active_locks_for_slots(session, [slot.id for slot in overlaps])
    if user_id is not None:
        locks = [lock for lock in locks if lock.user_id != user_id]
    if locks:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="slot is locked by another user")

    return await get_or_create_exact_slot(session, venue=venue, starts_at=start, ends_at=end)


def day_window(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def default_booking_hours() -> list[int]:
    return [8, 9, 10, 11, 12, 13, 18, 19, 20, 21, 22, 23]


async def availability_for_day(
    session: AsyncSession,
    *,
    venue: Venue,
    day: date,
    duration_minutes: int,
) -> list[tuple[datetime, datetime, int, SlotStatus, bool]]:
    await cleanup_expired_locks(session)
    rows: list[tuple[datetime, datetime, int, SlotStatus, bool]] = []
    for hour in default_booking_hours():
        starts_at = datetime.combine(day, time(hour=hour), tzinfo=timezone.utc)
        ends_at = starts_at + timedelta(minutes=duration_minutes)
        overlaps = await overlapping_slots(
            session,
            venue_id=venue.id,
            starts_at=starts_at,
            ends_at=ends_at,
        )
        status_value = SlotStatus.free
        available = True
        if any(slot.status == SlotStatus.booked for slot in overlaps):
            status_value = SlotStatus.booked
            available = False
        elif any(slot.status == SlotStatus.blocked for slot in overlaps):
            status_value = SlotStatus.blocked
            available = False
        else:
            locks = await active_locks_for_slots(session, [slot.id for slot in overlaps])
            if locks:
                available = False
        rows.append(
            (
                starts_at,
                ends_at,
                price_for_duration(venue, duration_minutes),
                status_value,
                available,
            )
        )
    return rows


def lock_expiry() -> datetime:
    return utcnow() + timedelta(minutes=settings.slot_lock_minutes)

