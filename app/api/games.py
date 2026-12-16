from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_player, get_current_user, get_optional_current_user
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import (AccountType, BookingStatus, GamePayment, GameStatus, GameType,
                              GenderFilter, ParticipantStatus, PaymentMode, SlotStatus)
from app.models import Booking, Club, Game, GameParticipant, TimeSlot, User, Venue
from app.schemas import GameCreateIn, GameJoinIn, GameRead
from app.services import payments
from app.services.serialization import game_read
from app.services.slots import ensure_slot_available, get_venue_or_404
from app.services.workflows import load_booking, new_invite_token

router = APIRouter(prefix="/games", tags=["games"])


@router.get("", response_model=list[GameRead])
async def list_games(response: Response, sport_id: str | None = None, date_from: date | None = None,
                     date_to: date | None = None, type: GameType | None = None,
                     gender_filter: GenderFilter | None = None, available_only: bool = True,
                     include_my_history: bool = False, current_user: User | None = Depends(get_optional_current_user),
                     session: AsyncSession = Depends(get_session)):
    response.headers["Cache-Control"] = "private, no-store"
    if include_my_history:
        if current_user is None:
            raise HTTPException(401, "Требуется вход")
        if current_user.account_type != AccountType.player:
            raise HTTPException(403, "Требуется аккаунт игрока")
    personal = or_(Game.organizer_id == current_user.id,
                   Game.participants.any(GameParticipant.user_id == current_user.id)) if current_user else False
    visible = and_(Venue.deleted_at.is_(None), Club.deleted_at.is_(None),
                   Booking.status.not_in(payments.TERMINAL), Game.status != GameStatus.cancelled)
    statement = select(Game.booking_id).join(Game.booking).join(Booking.time_slot).join(Booking.venue).join(Venue.club)
    statement = statement.where(or_(visible, personal) if include_my_history else visible).order_by(TimeSlot.starts_at)
    if sport_id:
        statement = statement.where(Game.sport_id == sport_id)
    if type:
        statement = statement.where(Game.type == type)
    if gender_filter:
        statement = statement.where(Game.gender_filter == gender_filter)
    if date_from:
        statement = statement.where(TimeSlot.starts_at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc))
    if date_to:
        statement = statement.where(TimeSlot.starts_at < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=timezone.utc))
    ids = list(await session.scalars(statement))
    rows = []
    for booking_id in ids:
        booking = await payments.locked_booking(session, booking_id)
        game = booking.game
        own = current_user and (game.organizer_id == current_user.id or any(
            p.user_id == current_user.id for p in game.participants))
        row = game_read(game, current_user)
        if ((booking.status not in payments.TERMINAL or (include_my_history and own))
                and (not available_only or row.free_places > 0 or (include_my_history and own))):
            rows.append(row)
        await session.commit()
    return rows


@router.post("", response_model=GameRead, status_code=201)
async def create_game(payload: GameCreateIn, user: User = Depends(get_current_player),
                      session: AsyncSession = Depends(get_session)):
    if payload.payment == GamePayment.free:
        raise HTTPException(422, "Бесплатные игры пока недоступны")
    venue = await get_venue_or_404(session, payload.venue_id, for_update=True)
    if not venue.capacity_min <= payload.capacity <= venue.capacity_max:
        raise HTTPException(422, "Число игроков не соответствует вместимости площадки")
    if payload.sport_id not in {s.id for s in venue.sports}:
        raise HTTPException(422, "Этот вид спорта недоступен на площадке")
    slot = await ensure_slot_available(session, venue=venue, starts_at=payload.starts_at,
        duration_minutes=payload.duration_minutes, user_id=user.id)
    split = payload.payment == GamePayment.shares
    amounts = payments.split_amounts(slot.price, payload.capacity) if split else [slot.price]
    booking = Booking(organizer_id=user.id, venue_id=venue.id, time_slot_id=slot.id,
        total_price=slot.price, players_count=payload.capacity, share_price=amounts[0],
        payment_mode=PaymentMode.split if split else PaymentMode.full,
        status=BookingStatus.collecting_shares, invite_token=new_invite_token("booking"),
        deadline_at=slot.starts_at - timedelta(hours=2), expires_at=slot.starts_at - timedelta(hours=2), shares=[])
    booking.venue = venue
    booking.time_slot = slot
    payments.set_booking_terms(booking, venue, slot)
    if payments.payment_now(booking) >= booking.deadline_at:
        raise HTTPException(409, "deadline passed")
    slot.status = SlotStatus.booked
    session.add(booking)
    await session.flush()
    await payments.create_shares(session, booking, user)
    game = Game(organizer_id=user.id, sport_id=payload.sport_id, booking=booking,
        booking_id=booking.id, capacity=payload.capacity, type=payload.type,
        gender_filter=payload.gender_filter, price_per_person=amounts[-1],
        invite_token=new_invite_token("game"), status=GameStatus.collecting, participants=[],
        level=payload.level, format=payload.format, description=payload.description)
    booking.game = game
    session.add(game)
    await session.flush()
    game.participants.append(GameParticipant(game_id=game.id, user_id=user.id, user=user,
        booking_share_id=booking.shares[0].id, status=ParticipantStatus.joined))
    await session.commit()
    return game_read((await load_booking(session, booking.id, populate_existing=True)).game, user)


async def game_booking(session, game_id):
    booking_id = await session.scalar(select(Game.booking_id).where(Game.id == game_id))
    if booking_id is None:
        raise HTTPException(404, "Игра не найдена")
    return await payments.locked_booking(session, booking_id)


@router.get("/{game_id}", response_model=GameRead)
async def get_game(game_id: UUID, response: Response, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(get_session)):
    booking = await game_booking(session, game_id)
    await session.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return game_read(booking.game, user)


@router.post("/{game_id}/join", response_model=GameRead, status_code=201)
async def join_game(game_id: UUID, payload: GameJoinIn | None = None, user: User = Depends(get_current_player),
                    session: AsyncSession = Depends(get_session)):
    booking = await game_booking(session, game_id)
    await payments.join_game_booking(session, booking, user, invite_token=payload.invite_token if payload else None)
    await session.commit()
    return game_read(booking.game, user)


@router.post("/{game_id}/leave", response_model=GameRead)
async def leave_game(game_id: UUID, user: User = Depends(get_current_player), session: AsyncSession = Depends(get_session)):
    booking = await game_booking(session, game_id)
    if booking.organizer_id == user.id:
        raise HTTPException(403, "Организатор может только отменить бронь целиком")
    participant = next((p for p in booking.game.participants if p.user_id == user.id
                        and p.status in {ParticipantStatus.joined, ParticipantStatus.pending}), None)
    if participant is None:
        raise HTTPException(404, "Вы не участвуете в этой игре")
    share = next((s for s in booking.shares if s.user_id == user.id and not s.released_for_refund), None)
    if share:
        await payments.release_share(session, booking, share, user)
    participant.status = ParticipantStatus.cancelled
    participant.booking_share_id = None
    await session.commit()
    return game_read(booking.game, user)


async def pending_participant(session, game_id, participant_id, user):
    booking = await game_booking(session, game_id)
    if booking.organizer_id != user.id:
        raise HTTPException(403, "Только организатор может рассматривать заявки")
    participant = next((p for p in booking.game.participants
                        if p.user_id == participant_id or p.id == participant_id), None)
    if participant is None:
        raise HTTPException(404, "Заявка не найдена")
    if participant.status != ParticipantStatus.pending:
        raise HTTPException(409, "Заявка уже рассмотрена")
    return booking, participant


@router.post("/{game_id}/participants/{participant_id}/approve", response_model=GameRead)
async def approve_game_participant(game_id: UUID, participant_id: UUID, user: User = Depends(get_current_player),
                                   session: AsyncSession = Depends(get_session)):
    booking, participant = await pending_participant(session, game_id, participant_id, user)
    await payments.require_joinable(session, booking)
    payments.ensure_gender_allowed(booking.game, participant.user)
    if sum(p.status == ParticipantStatus.joined for p in booking.game.participants) >= booking.game.capacity:
        raise HTTPException(409, "game is full")
    if booking.payment_mode == PaymentMode.split:
        share = await payments.assign_share(session, booking, participant.user)
        participant.booking_share_id = share.id
    participant.status = ParticipantStatus.joined
    await payments.notify(session, participant.user_id, "request_approved", "Вас взяли в игру",
        f"Организатор одобрил заявку на игру «{booking.venue.name}».", booking=booking,
        key=f"request_approved:{participant.id}:{participant.joined_at.isoformat()}")
    await session.commit()
    return game_read(booking.game, user)


@router.post("/{game_id}/participants/{participant_id}/reject", response_model=GameRead)
async def reject_game_participant(game_id: UUID, participant_id: UUID, user: User = Depends(get_current_player),
                                  session: AsyncSession = Depends(get_session)):
    booking, participant = await pending_participant(session, game_id, participant_id, user)
    participant.status = ParticipantStatus.rejected
    await payments.notify(session, participant.user_id, "request_rejected", "Заявку отклонили",
        f"Организатор отклонил заявку на игру «{booking.venue.name}».", booking=booking,
        key=f"request_rejected:{participant.id}:{participant.joined_at.isoformat()}")
    await session.commit()
    return game_read(booking.game, user)
