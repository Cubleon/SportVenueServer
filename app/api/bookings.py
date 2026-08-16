from datetime import timedelta
import math
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import BookingStatus, PaymentMode, ShareStatus, SlotStatus
from app.models import Booking, BookingShare, User, Venue
from app.schemas import BookingCreateIn, BookingJoinShareIn, BookingRead
from app.services.serialization import booking_read
from app.services.slots import ensure_slot_available, get_venue_or_404
from app.services.workflows import load_booking, new_invite_token

router = APIRouter(prefix="/bookings", tags=["bookings"])


def booking_options():
    return (
        selectinload(Booking.venue).selectinload(Venue.club),
        selectinload(Booking.venue).selectinload(Venue.sports),
        selectinload(Booking.time_slot),
        selectinload(Booking.shares).selectinload(BookingShare.user),
    )


@router.get("", response_model=list[BookingRead])
async def list_bookings(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[BookingRead]:
    statement = (
        select(Booking)
        .options(*booking_options())
        .where(
            or_(
                Booking.organizer_id == user.id,
                Booking.shares.any(BookingShare.user_id == user.id),
            )
        )
        .order_by(Booking.created_at.desc())
    )
    bookings = await session.scalars(statement)
    return [booking_read(booking) for booking in bookings.unique()]


@router.post("", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
async def create_booking(
    payload: BookingCreateIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingRead:
    venue = await get_venue_or_404(session, payload.venue_id)
    if payload.players < venue.capacity_min or payload.players > venue.capacity_max:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="players count is outside venue capacity",
        )

    slot = await ensure_slot_available(
        session,
        venue=venue,
        starts_at=payload.starts_at,
        duration_minutes=payload.duration_minutes,
        user_id=user.id,
    )
    slot.status = SlotStatus.booked
    total_price = slot.price
    share_price = math.ceil(total_price / payload.players)
    is_split_payment = payload.payment_mode == PaymentMode.split
    booking = Booking(
        organizer_id=user.id,
        venue_id=venue.id,
        time_slot_id=slot.id,
        total_price=total_price,
        players_count=payload.players,
        share_price=share_price,
        payment_mode=payload.payment_mode,
        status=(
            BookingStatus.collecting_shares
            if is_split_payment and payload.players > 1
            else BookingStatus.confirmed
        ),
        invite_token=new_invite_token("booking"),
        expires_at=(
            utcnow() + timedelta(hours=settings.split_collection_hours)
            if is_split_payment and payload.players > 1
            else None
        ),
    )
    session.add(booking)
    await session.flush()

    share = BookingShare(
        booking_id=booking.id,
        user_id=user.id,
        amount=share_price if is_split_payment else total_price,
        status=ShareStatus.joined,
    )
    session.add(share)
    await session.commit()
    saved = await load_booking(session, booking.id)
    return booking_read(saved)


@router.get("/{booking_id}", response_model=BookingRead)
async def get_booking(
    booking_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingRead:
    booking = await load_booking(session, booking_id)
    if booking is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="booking not found")
    if booking.organizer_id != user.id and all(share.user_id != user.id for share in booking.shares):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="booking is not available")
    return booking_read(booking)


@router.post("/{booking_id}/shares", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
async def join_booking_share(
    booking_id: UUID,
    payload: BookingJoinShareIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingRead:
    booking = await load_booking(session, booking_id)
    if booking is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="booking not found")
    if payload.invite_token and payload.invite_token != booking.invite_token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid invite token")
    if booking.status != BookingStatus.collecting_shares:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="booking is not collecting shares")

    existing_share = next((share for share in booking.shares if share.user_id == user.id), None)
    if existing_share is not None:
        return booking_read(booking)

    active_shares = [
        share
        for share in booking.shares
        if share.status == ShareStatus.joined
    ]
    if len(active_shares) >= booking.players_count:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="all shares are already assigned")

    share = BookingShare(
        booking_id=booking.id,
        user_id=user.id,
        amount=booking.share_price,
        status=ShareStatus.joined,
    )
    session.add(share)
    if len(active_shares) + 1 >= booking.players_count:
        booking.status = BookingStatus.confirmed
        booking.expires_at = None
    await session.commit()
    saved = await load_booking(session, booking.id)
    return booking_read(saved)


@router.post("/{booking_id}/cancel", response_model=BookingRead)
async def cancel_booking(
    booking_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingRead:
    booking = await load_booking(session, booking_id)
    if booking is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="booking not found")
    if booking.organizer_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="only organizer can cancel booking")
    if booking.status in {BookingStatus.cancelled, BookingStatus.expired}:
        return booking_read(booking)

    booking.status = BookingStatus.cancelled
    if booking.time_slot.status in {SlotStatus.booked, SlotStatus.blocked}:
        booking.time_slot.status = SlotStatus.free
    for share in booking.shares:
        if share.status == ShareStatus.joined:
            share.status = ShareStatus.cancelled
    await session.commit()
    saved = await load_booking(session, booking.id)
    return booking_read(saved)
