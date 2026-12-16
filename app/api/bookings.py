from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_player, get_optional_current_user
from app.db.session import get_session
from app.domain.enums import BookingStatus, ParticipantStatus, PaymentMode, ShareStatus, SlotStatus
from app.models import Booking, BookingShare, User
from app.schemas import BookingCreateIn, BookingJoinShareIn, BookingRead, ShareClaimIn
from app.services import payments
from app.services.serialization import booking_read
from app.services.slots import ensure_slot_available, get_venue_or_404
from app.services.workflows import load_booking, matches_booking_invite, new_invite_token

router = APIRouter(prefix="/bookings", tags=["bookings"])


@router.get("", response_model=list[BookingRead])
async def list_bookings(response: Response, user: User = Depends(get_current_player),
                        session: AsyncSession = Depends(get_session)):
    response.headers["Cache-Control"] = "private, no-store"
    ids = list(await session.scalars(select(Booking.id).where(or_(
        Booking.organizer_id == user.id, Booking.shares.any(BookingShare.user_id == user.id),
    )).order_by(Booking.created_at.desc())))
    rows = []
    for booking_id in ids:
        booking = await payments.locked_booking(session, booking_id)
        rows.append(booking_read(booking, user))
        await session.commit()
    return rows


@router.post("", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
async def create_booking(payload: BookingCreateIn, user: User = Depends(get_current_player),
                         session: AsyncSession = Depends(get_session)):
    venue = await get_venue_or_404(session, payload.venue_id, for_update=True)
    if not venue.capacity_min <= payload.players <= venue.capacity_max:
        raise HTTPException(422, "Число игроков не соответствует вместимости площадки")
    slot = await ensure_slot_available(session, venue=venue, starts_at=payload.starts_at,
        duration_minutes=payload.duration_minutes, user_id=user.id)
    booking = Booking(organizer_id=user.id, venue_id=venue.id, time_slot_id=slot.id,
        total_price=slot.price, players_count=payload.players,
        share_price=(slot.price if payload.payment_mode == PaymentMode.full
                     else payments.split_amounts(slot.price, payload.players)[0]),
        payment_mode=payload.payment_mode, status=BookingStatus.collecting_shares,
        invite_token=new_invite_token("booking"), deadline_at=slot.starts_at - timedelta(hours=2),
        expires_at=slot.starts_at - timedelta(hours=2), shares=[], game=None)
    booking.venue = venue
    booking.time_slot = slot
    payments.set_booking_terms(booking, venue, slot)
    if payments.payment_now(booking) >= booking.deadline_at:
        raise HTTPException(409, "deadline passed")
    slot.status = SlotStatus.booked
    session.add(booking)
    await session.flush()
    await payments.create_shares(session, booking, user)
    await session.commit()
    return booking_read(await load_booking(session, booking.id), user)


@router.get("/{booking_id}", response_model=BookingRead)
async def get_booking(booking_id: UUID, response: Response,
                      invite_token: str | None = Query(default=None, max_length=80),
                      user: User | None = Depends(get_optional_current_user),
                      session: AsyncSession = Depends(get_session)):
    booking = await payments.locked_booking(session, booking_id)
    participant = user is not None and (
        booking.organizer_id == user.id
        or any(share.user_id == user.id for share in booking.shares)
        or (booking.game is not None and any(
            player.user_id == user.id and player.status == ParticipantStatus.joined
            for player in booking.game.participants
        ))
    )
    if not participant and not matches_booking_invite(booking, invite_token):
        raise HTTPException(404, "Бронь не найдена")
    await session.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return booking_read(booking, user)


@router.post("/{booking_id}/shares", response_model=BookingRead, status_code=201)
async def join_booking_share(booking_id: UUID, payload: BookingJoinShareIn | None = None,
                             user: User = Depends(get_current_player), session: AsyncSession = Depends(get_session)):
    booking = await payments.locked_booking(session, booking_id)
    invite_token = payload.invite_token if payload else None
    if booking.game:
        await payments.join_game_booking(session, booking, user, invite_token=invite_token, via_booking=True)
    else:
        if not matches_booking_invite(booking, invite_token):
            raise HTTPException(403, "Неверная ссылка приглашения")
        await payments.require_joinable(session, booking)
        await payments.assign_share(session, booking, user)
    await session.commit()
    return booking_read(await load_booking(session, booking_id, populate_existing=True), user)


@router.post("/{booking_id}/shares/{share_id}/claim", response_model=BookingRead)
async def claim_share(booking_id: UUID, share_id: UUID, payload: ShareClaimIn | None = None,
                      user: User = Depends(get_current_player), session: AsyncSession = Depends(get_session)):
    booking = await payments.locked_booking(session, booking_id)
    share = next((s for s in booking.shares if s.id == share_id), None)
    if share is None:
        raise HTTPException(404, "Доля не найдена")
    if share.user_id != user.id:
        raise HTTPException(403, "Это доля другого игрока")
    await payments.require_joinable(session, booking)
    if share.status == ShareStatus.pending_confirmation:
        await session.commit()
        return booking_read(booking, user)
    if share.status not in payments.RELEASABLE:
        raise HTTPException(409, "share is paid")
    payments.transition_share(session, share, ShareStatus.pending_confirmation, actor_id=user.id)
    from app.core.security import utcnow
    share.claimed_at = utcnow()
    share.payer_name = payload.payer_name.strip() if payload and payload.payer_name else None
    share.note = None
    payments.email_event(session, booking, "claim", share)
    await session.commit()
    return booking_read(booking, user)


@router.post("/{booking_id}/shares/{share_id}/release", response_model=BookingRead)
async def release_booking_share(booking_id: UUID, share_id: UUID, user: User = Depends(get_current_player),
                                session: AsyncSession = Depends(get_session)):
    booking = await payments.locked_booking(session, booking_id)
    share = next((s for s in booking.shares if s.id == share_id), None)
    if share is None:
        raise HTTPException(404, "Доля не найдена")
    await payments.release_share(session, booking, share, user)
    await session.commit()
    return booking_read(booking, user)


@router.post("/{booking_id}/shares/{share_id}/refuse", response_model=BookingRead)
async def refuse_booking_share(booking_id: UUID, share_id: UUID, user: User = Depends(get_current_player),
                               session: AsyncSession = Depends(get_session)):
    booking = await payments.locked_booking(session, booking_id)
    share = next((s for s in booking.shares if s.id == share_id), None)
    if share is None:
        raise HTTPException(404, "Доля не найдена")
    await payments.refuse_share(session, booking, share, user)
    await session.commit()
    return booking_read(booking, user)


@router.post("/{booking_id}/cancel", response_model=BookingRead)
async def cancel_booking(booking_id: UUID, user: User = Depends(get_current_player),
                         session: AsyncSession = Depends(get_session)):
    # Keep the initial load for the existing concurrent-cancel regression test.
    booking = await load_booking(session, booking_id)
    if booking is None:
        raise HTTPException(404, "Бронь не найдена")
    if booking.organizer_id != user.id:
        raise HTTPException(403, "only organizer can cancel booking")
    booking = await payments.locked_booking(session, booking_id)
    await payments.close_booking(session, booking, BookingStatus.cancelled, actor_id=user.id)
    await session.commit()
    return booking_read(booking, user)
