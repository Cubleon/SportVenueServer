from datetime import date
from uuid import UUID

from fastapi import HTTPException, APIRouter, Depends, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.dependencies import get_current_player
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import PartnerStatus, SlotStatus, SubmissionStatus
from app.models import VenueSubmission, Club, SlotLock, Sport, User, Venue
from app.schemas import ClubRead, SlotLockIn, SlotLockRead, SportRead, TimeSlotRead, VenueRead
from app.services.serialization import (
    club_read,
    public_venue_read,
    sport_read,
    time_slot_read,
    venue_read,
    virtual_time_slot_read,
)
from app.services.slots import (
    availability_for_day,
    ensure_slot_available,
    get_venue_or_404,
    lock_expiry,
)

router = APIRouter(tags=["catalog"])


@router.get("/sports", response_model=list[SportRead])
async def list_sports(session: AsyncSession = Depends(get_session)) -> list[SportRead]:
    sports = await session.scalars(select(Sport).order_by(Sport.sort_order))
    return [sport_read(sport) for sport in sports]


@router.get("/clubs", response_model=list[ClubRead])
async def list_clubs(
    city_id: str = "moscow",
    sport_id: str | None = None,
    q: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[ClubRead]:
    statement = (
        select(Club)
        .options(selectinload(Club.venues).selectinload(Venue.sports))
        .where(Club.city_id == city_id, Club.partner_status == PartnerStatus.active, Club.deleted_at.is_(None))
        .order_by(Club.name)
    )
    if sport_id:
        statement = statement.join(Club.venues).join(Venue.sports).where(Sport.id == sport_id, Venue.deleted_at.is_(None)).distinct()
    if q:
        like = f"%{q.lower()}%"
        statement = statement.where(or_(Club.name.ilike(like), Club.address.ilike(like)))
    clubs = await session.scalars(statement)
    return [club_read(club) for club in clubs.unique()]


@router.get("/venues", response_model=list[VenueRead])
async def list_venues(
    city_id: str = "moscow",
    sport_id: str | None = None,
    q: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[VenueRead]:
    statement = (
        select(Venue)
        .join(Venue.club)
        .options(selectinload(Venue.club), selectinload(Venue.sports))
        .where(Club.city_id == city_id, Club.partner_status == PartnerStatus.active,
               Club.deleted_at.is_(None), Venue.deleted_at.is_(None))
        .order_by(Venue.name)
    )
    if sport_id:
        statement = statement.join(Venue.sports).where(Sport.id == sport_id).distinct()
    if q:
        like = f"%{q.lower()}%"
        statement = statement.where(
            or_(
                Venue.name.ilike(like),
                Club.name.ilike(like),
                Club.address.ilike(like),
            )
        )
    venues = await session.scalars(statement)
    result = [venue_read(venue) for venue in venues.unique()]
    public_query = select(VenueSubmission).where(
        VenueSubmission.city_id == city_id, VenueSubmission.status == SubmissionStatus.approved,
    )
    if sport_id:
        public_query = public_query.where(VenueSubmission.sport_ids.contains([sport_id]))
    if q:
        public_query = public_query.where(or_(VenueSubmission.name.ilike(like), VenueSubmission.address.ilike(like)))
    public_venues = await session.scalars(public_query)
    result.extend(public_venue_read(row) for row in public_venues)
    return sorted(result, key=lambda venue: venue.name.casefold())


@router.get("/venues/{venue_id}", response_model=VenueRead)
async def get_venue(venue_id: str, session: AsyncSession = Depends(get_session)) -> VenueRead:
    if venue_id.startswith("public-"):
        try:
            submission_id = UUID(venue_id.removeprefix("public-"))
        except ValueError:
            raise HTTPException(status_code=404, detail="venue not found")
        submission = await session.scalar(select(VenueSubmission).where(
            VenueSubmission.id == submission_id, VenueSubmission.status == SubmissionStatus.approved,
        ))
        if submission is None:
            raise HTTPException(status_code=404, detail="venue not found")
        return public_venue_read(submission)
    return venue_read(await get_venue_or_404(session, venue_id))


@router.get("/venues/{venue_id}/slots", response_model=list[TimeSlotRead])
async def list_venue_slots(
    venue_id: str,
    day: date | None = Query(default=None),
    duration_minutes: int = Query(default=60, ge=60, le=240),
    session: AsyncSession = Depends(get_session),
) -> list[TimeSlotRead]:
    venue = await get_venue_or_404(session, venue_id)
    selected_day = day
    rows = await availability_for_day(
        session,
        venue=venue,
        day=selected_day,
        duration_minutes=duration_minutes,
    )
    return [
        virtual_time_slot_read(
            venue_id=venue.id,
            starts_at=starts_at,
            ends_at=ends_at,
            price=price,
            status=slot_status,
            is_available=is_available,
        )
        for starts_at, ends_at, price, slot_status, is_available in rows
    ]


@router.post("/venues/{venue_id}/locks", response_model=SlotLockRead, status_code=status.HTTP_201_CREATED)
async def lock_venue_slot(
    venue_id: str,
    payload: SlotLockIn,
    user: User = Depends(get_current_player),
    session: AsyncSession = Depends(get_session),
) -> SlotLockRead:
    venue = await get_venue_or_404(session, venue_id, for_update=True)
    slot = await ensure_slot_available(
        session,
        venue=venue,
        starts_at=payload.starts_at,
        duration_minutes=payload.duration_minutes,
        user_id=user.id,
    )

    existing = None
    locks = await session.scalars(
        select(SlotLock).where(
            SlotLock.time_slot_id == slot.id,
            SlotLock.user_id == user.id,
            SlotLock.released_at.is_(None),
        )
    )
    existing = locks.first()
    if existing is None:
        existing = SlotLock(
            time_slot_id=slot.id,
            user_id=user.id,
            expires_at=lock_expiry(),
        )
        session.add(existing)
    else:
        existing.expires_at = lock_expiry()

    await session.commit()
    await session.refresh(existing)
    slot.status = SlotStatus.free
    return SlotLockRead(id=existing.id, time_slot=time_slot_read(slot), expires_at=existing.expires_at)
