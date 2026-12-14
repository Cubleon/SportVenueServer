from datetime import date, datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.security import utcnow
from app.domain.enums import PartnerStatus, SlotStatus
from app.models import City, Club, SlotLock, TimeSlot, Venue, VenueAvailability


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


async def lock_club_record(session: AsyncSession, club_id: str) -> Club | None:
    """All catalogue/reservation writes acquire Club before Venue rows."""
    return await session.scalar(select(Club).where(Club.id == club_id).with_for_update()
                                .execution_options(populate_existing=True))


async def lock_venue_record(session: AsyncSession, venue_id: str) -> Venue | None:
    club_id = await session.scalar(select(Venue.club_id).where(Venue.id == venue_id))
    if club_id is None:
        return None
    if await lock_club_record(session, club_id) is None:
        return None
    return await session.scalar(select(Venue).where(Venue.id == venue_id).with_for_update()
        .options(selectinload(Venue.club), selectinload(Venue.sports))
        .execution_options(populate_existing=True))


async def get_venue_or_404(session: AsyncSession, venue_id: str, *, for_update=False) -> Venue:
    if for_update:
        venue = await lock_venue_record(session, venue_id)
        # Recheck the fresh rows after any wait for a concurrent deletion.
        if (venue is None or venue.deleted_at is not None or venue.club.deleted_at is not None
                or venue.club.partner_status != PartnerStatus.active):
            raise HTTPException(status_code=404, detail="venue not found")
        return venue
    venue = await session.scalar(select(Venue).join(Club).where(
        Venue.id == venue_id, Club.partner_status == PartnerStatus.active,
        Venue.deleted_at.is_(None), Club.deleted_at.is_(None),
    ).options(selectinload(Venue.club), selectinload(Venue.sports)))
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
        if slot.status == SlotStatus.free:
            slot.price = price_for_duration(venue, int((ends_at - starts_at).total_seconds() // 60))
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
    # A venue row always exists, even when no slots do. Locking only overlapping
    # slots would let concurrent first bookings reserve overlapping intervals.
    venue = await get_venue_or_404(session, venue.id, for_update=True)
    await cleanup_expired_locks(session)
    start, end = slot_bounds(starts_at, duration_minutes)
    if venue.managed_schedule:
        if starts_at.tzinfo is None:
            raise HTTPException(status_code=422, detail="timezone is required")
        if start <= utcnow():
            raise HTTPException(status_code=409, detail="slot is in the past")
        if start.minute not in {0, 30} or start.second or start.microsecond:
            raise HTTPException(status_code=422, detail="use 30 minute boundaries")
        windows = list(await session.scalars(select(VenueAvailability).where(
            VenueAvailability.venue_id == venue.id,
            VenueAvailability.starts_at < end, VenueAvailability.ends_at > start,
        ).order_by(VenueAvailability.starts_at)))
        if not schedule_covers(windows, start, end):
            raise HTTPException(status_code=409, detail="slot is outside published availability")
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


def schedule_covers(windows: list[VenueAvailability], start: datetime, end: datetime) -> bool:
    """Adjacent published windows can cover a single booking without a gap."""
    cursor = start
    for window in windows:
        if window.starts_at > cursor:
            break
        cursor = max(cursor, window.ends_at)
        if cursor >= end:
            return True
    return False


async def availability_for_day(
    session: AsyncSession,
    *,
    venue: Venue,
    day: date | None,
    duration_minutes: int,
) -> list[tuple[datetime, datetime, int, SlotStatus, bool]]:
    if duration_minutes not in range(60, 241, 30):
        raise HTTPException(status_code=422, detail="duration must be 60 to 240 minutes in 30 minute increments")
    await cleanup_expired_locks(session)
    if venue.managed_schedule:
        timezone_name = await session.scalar(select(City.timezone).join(Club).where(Club.id == venue.club_id))
        tz = ZoneInfo(timezone_name or "Europe/Moscow")
        selected_day = day or utcnow().astimezone(tz).date()
        day_start = datetime.combine(selected_day, time.min, tzinfo=tz).astimezone(timezone.utc)
        day_end = datetime.combine(selected_day + timedelta(days=1), time.min, tzinfo=tz).astimezone(timezone.utc)
        windows = list(await session.scalars(select(VenueAvailability).where(
            VenueAvailability.venue_id == venue.id,
            VenueAvailability.starts_at < day_end + timedelta(minutes=duration_minutes),
            VenueAvailability.ends_at > day_start,
        ).order_by(VenueAvailability.starts_at)))
        candidates = []
        current = day_start
        while current < day_end:
            if current > utcnow() and schedule_covers(windows, current, current + timedelta(minutes=duration_minutes)):
                candidates.append(current)
            current += timedelta(minutes=30)
    else:
        selected_day = day or utcnow().date()
        candidates = [datetime.combine(selected_day, time(hour=hour), tzinfo=timezone.utc)
                      for hour in default_booking_hours()]
    rows: list[tuple[datetime, datetime, int, SlotStatus, bool]] = []
    for starts_at in candidates:
        ends_at = starts_at + timedelta(minutes=duration_minutes)
        overlaps = await overlapping_slots(session, venue_id=venue.id, starts_at=starts_at, ends_at=ends_at)
        status_value = SlotStatus.free
        available = True
        if any(slot.status == SlotStatus.booked for slot in overlaps):
            status_value = SlotStatus.booked
            available = False
        elif any(slot.status == SlotStatus.blocked for slot in overlaps):
            status_value = SlotStatus.blocked
            available = False
        elif await active_locks_for_slots(session, [slot.id for slot in overlaps]):
            available = False
        rows.append((starts_at, ends_at, price_for_duration(venue, duration_minutes), status_value, available))
    return rows


def lock_expiry() -> datetime:
    return utcnow() + timedelta(minutes=settings.slot_lock_minutes)

