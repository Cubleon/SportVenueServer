"""Self-service catalogue and schedule management for club accounts."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.dependencies import get_current_club
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import BookingStatus, ClubBookingStatus, PartnerStatus, ShareStatus, SlotStatus
from app.models import Booking, BookingShare, City, Club, Sport, TimeSlot, User, Venue, VenueAvailability
from app.schemas import (
    BookingRead, ClubAccountUpdateIn, ClubBookingDecisionIn, ClubCreateIn, ClubRead,
    ClubRefundExpenseIn, ClubRefundExpenseRead, ClubUpdateIn, ClubVenueCreateIn, ClubVenueUpdateIn,
    UserRead, VenueAvailabilityIn, VenueAvailabilityRead, VenueRead,
)
from app.services import payments
from app.services.serialization import booking_read, club_read, user_read, venue_read
from app.services.club_deletion import ensure_can_archive
from app.services.slots import (
    active_locks_for_slots, lock_club_record, lock_venue_record, overlapping_slots,
)

router = APIRouter(prefix="/club", tags=["club"])


async def owned_club(session: AsyncSession, user: User, club_id: str, *, lock=False) -> Club:
    if lock:
        club = await lock_club_record(session, club_id)
    else:
        club = await session.scalar(select(Club).where(Club.id == club_id)
            .options(selectinload(Club.venues).selectinload(Venue.sports)))
    if club is None or club.owner_user_id != user.id or club.deleted_at is not None:
        raise HTTPException(status_code=404, detail="club not found")
    return club


async def owned_venue(session: AsyncSession, user: User, venue_id: str, *, lock=False) -> Venue:
    if lock:
        venue = await lock_venue_record(session, venue_id)
    else:
        venue = await session.scalar(select(Venue).where(Venue.id == venue_id)
            .options(selectinload(Venue.club), selectinload(Venue.sports)))
    if (venue is None or venue.club.owner_user_id != user.id
            or venue.deleted_at is not None or venue.club.deleted_at is not None):
        raise HTTPException(status_code=404, detail="venue not found")
    return venue


async def selected_sports(session: AsyncSession, ids: list[str]) -> list[Sport]:
    sports = list(await session.scalars(select(Sport).where(Sport.id.in_(ids)).order_by(Sport.sort_order)))
    if len(sports) != len(set(ids)):
        raise HTTPException(status_code=422, detail="unknown sport id")
    return sports


@router.get("/clubs", response_model=list[ClubRead])
async def list_owned_clubs(
    user: User = Depends(get_current_club), session: AsyncSession = Depends(get_session),
) -> list[ClubRead]:
    clubs = await session.scalars(
        select(Club).where(Club.owner_user_id == user.id, Club.deleted_at.is_(None)).order_by(Club.created_at)
        .options(selectinload(Club.venues).selectinload(Venue.sports))
    )
    return [club_read(item) for item in clubs]


@router.post("/clubs", response_model=ClubRead, status_code=status.HTTP_201_CREATED)
async def create_club(
    payload: ClubCreateIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> ClubRead:
    if await session.get(City, payload.city_id) is None:
        raise HTTPException(status_code=422, detail="unknown city id")
    club = Club(id="club_" + uuid4().hex, owner_user_id=user.id, **payload.model_dump(),
                photos=[], working_hours={}, partner_status=PartnerStatus.active, venues=[])
    session.add(club)
    await session.commit()
    return club_read(club)


@router.patch("/clubs/{club_id}", response_model=ClubRead)
async def update_club(
    club_id: str, payload: ClubUpdateIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> ClubRead:
    club = await owned_club(session, user, club_id, lock=True)
    for field, value in payload.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(club, field, value)
    await session.commit()
    return club_read(club)


@router.get("/bookings", response_model=list[BookingRead])
async def pending_club_bookings(
    user: User = Depends(get_current_club), session: AsyncSession = Depends(get_session),
):
    ids = list(await session.scalars(select(Booking.id).join(Booking.venue).join(Venue.club).where(
        Club.owner_user_id == user.id, Booking.club_status == ClubBookingStatus.pending,
        Booking.status.in_(payments.ACTIVE),
    ).order_by(Booking.club_response_deadline_at)))
    rows = []
    for booking_id in ids:
        booking = await payments.locked_booking(session, booking_id)
        if booking.status in payments.ACTIVE and booking.club_status == ClubBookingStatus.pending:
            rows.append(booking_read(booking, user))
        await session.commit()
    return rows


async def booking_for_club(session, booking_id, user):
    booking = await payments.locked_booking(session, booking_id)
    if booking.venue.club.owner_user_id != user.id:
        raise HTTPException(404, "Бронь не найдена")
    return booking


@router.post("/bookings/{booking_id}/decision", response_model=BookingRead)
async def decide_club_booking(
    booking_id: UUID, payload: ClubBookingDecisionIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
):
    booking = await booking_for_club(session, booking_id, user)
    if booking.club_status == payload.status:
        await session.commit()
        return booking_read(booking, user)
    if booking.status not in payments.ACTIVE or booking.club_status != ClubBookingStatus.pending:
        await session.commit()
        raise HTTPException(409, "Бронь больше не ждёт ответа клуба")
    booking.club_status = payload.status
    if payload.status == ClubBookingStatus.confirmed:
        booking.club_confirmed_at = utcnow()
        await payments.reconcile_booking(session, booking)
    else:
        await payments.close_booking(session, booking, BookingStatus.cancelled, actor_id=user.id)
    await session.commit()
    return booking_read(booking, user)


@router.get("/refund-expenses", response_model=list[ClubRefundExpenseRead])
async def list_club_refund_expenses(
    user: User = Depends(get_current_club), session: AsyncSession = Depends(get_session),
):
    rows = await session.execute(select(
        BookingShare.booking_id, BookingShare.id.label("share_id"), Venue.name.label("venue_name"),
        TimeSlot.starts_at, BookingShare.amount, BookingShare.expense_report_until,
    ).join(BookingShare.booking).join(Booking.venue).join(Venue.club).join(Booking.time_slot).where(
        Club.owner_user_id == user.id, BookingShare.status == ShareStatus.refund_due,
        BookingShare.refund_amount.is_(None), BookingShare.expense_report_until > utcnow(),
    ).order_by(BookingShare.expense_report_until))
    return rows.mappings().all()


@router.post("/bookings/{booking_id}/shares/{share_id}/expenses", status_code=204)
async def report_club_refund_expenses(
    booking_id: UUID, share_id: UUID, payload: ClubRefundExpenseIn,
    user: User = Depends(get_current_club), session: AsyncSession = Depends(get_session),
):
    booking = await booking_for_club(session, booking_id, user)
    share = next((share for share in booking.shares if share.id == share_id), None)
    if share is None:
        raise HTTPException(404, "Доля не найдена")
    if share.expense_report_until is None or share.refund_amount is not None or share.status != ShareStatus.refund_due:
        await session.commit()
        raise HTTPException(409, "Приём расходов по доле завершён")
    payments.set_refund_amount(session, booking, share, max(0, share.amount - payload.expenses),
                               actor_id=user.id, expenses=payload.expenses)
    await session.commit()


@router.get("/venues", response_model=list[VenueRead])
async def list_owned_venues(
    user: User = Depends(get_current_club), session: AsyncSession = Depends(get_session),
) -> list[VenueRead]:
    venues = await session.scalars(
        select(Venue).join(Club).where(Club.owner_user_id == user.id,
                                                     Club.deleted_at.is_(None), Venue.deleted_at.is_(None)).order_by(Venue.created_at)
        .options(selectinload(Venue.club), selectinload(Venue.sports))
    )
    return [venue_read(item) for item in venues]


@router.post("/clubs/{club_id}/venues", response_model=VenueRead, status_code=status.HTTP_201_CREATED)
async def create_venue(
    club_id: str, payload: ClubVenueCreateIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> VenueRead:
    club = await owned_club(session, user, club_id, lock=True)
    sports = await selected_sports(session, payload.sport_ids)
    venue = Venue(id="venue_" + uuid4().hex, club_id=club.id, club=club,
                  **payload.model_dump(exclude={"sport_ids"}), sports=sports,
                  managed_schedule=True, rating=0)
    session.add(venue)
    await session.commit()
    return venue_read(venue)


@router.patch("/venues/{venue_id}", response_model=VenueRead)
async def update_venue(
    venue_id: str, payload: ClubVenueUpdateIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> VenueRead:
    venue = await owned_venue(session, user, venue_id, lock=True)
    values = payload.model_dump(exclude_unset=True, exclude_none=True)
    minimum = values.get("capacity_min", venue.capacity_min)
    maximum = values.get("capacity_max", venue.capacity_max)
    if minimum > maximum:
        raise HTTPException(status_code=422, detail="maximum capacity must not be below minimum")
    if "sport_ids" in values:
        venue.sports = await selected_sports(session, values.pop("sport_ids"))
    for field, value in values.items():
        setattr(venue, field, value)
    await session.commit()
    return venue_read(venue)


@router.get("/venues/{venue_id}/availability", response_model=list[VenueAvailabilityRead])
async def list_availability(
    venue_id: str, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> list[VenueAvailabilityRead]:
    await owned_venue(session, user, venue_id)
    windows = await session.scalars(
        select(VenueAvailability).where(VenueAvailability.venue_id == venue_id)
        .order_by(VenueAvailability.starts_at)
    )
    return [VenueAvailabilityRead.model_validate(window) for window in windows]


@router.post("/venues/{venue_id}/availability", response_model=VenueAvailabilityRead,
             status_code=status.HTTP_201_CREATED)
async def publish_availability(
    venue_id: str, payload: VenueAvailabilityIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> VenueAvailabilityRead:
    await owned_venue(session, user, venue_id, lock=True)
    if payload.starts_at <= utcnow():
        raise HTTPException(status_code=422, detail="publish future availability")
    conflict = await session.scalar(select(VenueAvailability.id).where(
        VenueAvailability.venue_id == venue_id,
        VenueAvailability.starts_at < payload.ends_at,
        VenueAvailability.ends_at > payload.starts_at,
    ).limit(1))
    if conflict is not None:
        raise HTTPException(status_code=409, detail="availability intervals overlap")
    window = VenueAvailability(venue_id=venue_id, **payload.model_dump())
    session.add(window)
    await session.commit()
    return VenueAvailabilityRead.model_validate(window)


@router.delete("/venues/{venue_id}/availability/{window_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_availability(
    venue_id: str, window_id: UUID, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await owned_venue(session, user, venue_id, lock=True)
    window = await session.scalar(select(VenueAvailability).where(
        VenueAvailability.id == window_id, VenueAvailability.venue_id == venue_id,
    ))
    if window is None:
        raise HTTPException(status_code=404, detail="availability interval not found")
    overlaps = await overlapping_slots(session, venue_id=venue_id, starts_at=window.starts_at,
                                       ends_at=window.ends_at)
    if any(slot.status in {SlotStatus.booked, SlotStatus.blocked} for slot in overlaps):
        raise HTTPException(status_code=409, detail="availability has existing bookings")
    if await active_locks_for_slots(session, [slot.id for slot in overlaps]):
        raise HTTPException(status_code=409, detail="availability has active booking locks")
    await session.delete(window)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/account", response_model=UserRead)
async def update_club_account(
    payload: ClubAccountUpdateIn, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> UserRead:
    user.club_name = payload.club_name
    await session.commit()
    return user_read(user)


@router.delete("/venues/{venue_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_venue(
    venue_id: str, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> Response:
    venue = await owned_venue(session, user, venue_id, lock=True)
    await ensure_can_archive(session, [venue.id])
    venue.deleted_at = utcnow()
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/clubs/{club_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_club(
    club_id: str, user: User = Depends(get_current_club),
    session: AsyncSession = Depends(get_session),
) -> Response:
    club = await owned_club(session, user, club_id, lock=True)
    # The parent lock also serializes venue creation and every child mutation.
    venues = list(await session.scalars(select(Venue).where(
        Venue.club_id == club.id, Venue.deleted_at.is_(None),
    ).order_by(Venue.id).with_for_update().execution_options(populate_existing=True)))
    await ensure_can_archive(session, [venue.id for venue in venues])
    deleted_at = utcnow()
    club.deleted_at = deleted_at
    for venue in venues:
        venue.deleted_at = deleted_at
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
