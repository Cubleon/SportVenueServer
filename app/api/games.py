from datetime import date, datetime, time, timedelta, timezone
import math
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import (
    BookingStatus,
    GameType,
    Gender,
    GenderFilter,
    PaymentMode,
    ParticipantStatus,
    ShareStatus,
    SlotStatus,
)
from app.models import Booking, BookingShare, Game, GameParticipant, Sport, TimeSlot, User, Venue
from app.schemas import GameCreateIn, GameJoinIn, GameRead
from app.services.serialization import game_read
from app.services.slots import ensure_slot_available, get_venue_or_404
from app.services.workflows import load_game, new_invite_token, refresh_game_status

router = APIRouter(prefix="/games", tags=["games"])


def game_options():
    return (
        selectinload(Game.booking).selectinload(Booking.venue).selectinload(Venue.club),
        selectinload(Game.booking).selectinload(Booking.venue).selectinload(Venue.sports),
        selectinload(Game.booking).selectinload(Booking.time_slot),
        selectinload(Game.booking).selectinload(Booking.shares),
        selectinload(Game.participants).selectinload(GameParticipant.user),
        selectinload(Game.participants).selectinload(GameParticipant.booking_share),
        selectinload(Game.sport),
    )


def ensure_gender_allowed(game: Game, user: User) -> None:
    if game.gender_filter == GenderFilter.men and user.gender not in {Gender.male, None}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="game is for men only")
    if game.gender_filter == GenderFilter.women and user.gender not in {Gender.female, None}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="game is for women only")


def active_participants(game: Game) -> list[GameParticipant]:
    return [
        participant
        for participant in game.participants
        if participant.status not in {ParticipantStatus.rejected, ParticipantStatus.cancelled}
    ]


async def create_participant_share(
    session: AsyncSession,
    *,
    game: Game,
    user: User,
    participant: GameParticipant,
) -> BookingShare:
    share = BookingShare(
        booking_id=game.booking_id,
        user_id=user.id,
        amount=game.price_per_person,
        status=ShareStatus.joined,
    )
    session.add(share)
    await session.flush()
    participant.booking_share_id = share.id
    participant.status = ParticipantStatus.joined
    refresh_game_status(game)
    return share


@router.get("", response_model=list[GameRead])
async def list_games(
    sport_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    type: GameType | None = None,
    gender_filter: GenderFilter | None = None,
    available_only: bool = True,
    session: AsyncSession = Depends(get_session),
) -> list[GameRead]:
    statement = (
        select(Game)
        .join(Game.booking)
        .join(Booking.time_slot)
        .options(*game_options())
        .order_by(TimeSlot.starts_at)
    )
    if sport_id:
        statement = statement.where(Game.sport_id == sport_id)
    if type:
        statement = statement.where(Game.type == type)
    if gender_filter:
        statement = statement.where(Game.gender_filter == gender_filter)
    if date_from:
        statement = statement.where(
            TimeSlot.starts_at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        )
    if date_to:
        statement = statement.where(
            TimeSlot.starts_at < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=timezone.utc)
        )
    games = [game for game in (await session.scalars(statement)).unique()]
    if available_only:
        games = [game for game in games if len(active_participants(game)) < game.capacity]
    return [game_read(game) for game in games]


@router.post("", response_model=GameRead, status_code=status.HTTP_201_CREATED)
async def create_game(
    payload: GameCreateIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> GameRead:
    venue = await get_venue_or_404(session, payload.venue_id)
    if payload.capacity < venue.capacity_min or payload.capacity > venue.capacity_max:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="capacity is outside venue limits")
    if payload.sport_id not in {sport.id for sport in venue.sports}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="venue does not support sport")
    sport = await session.get(Sport, payload.sport_id)
    if sport is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="unknown sport")

    slot = await ensure_slot_available(
        session,
        venue=venue,
        starts_at=payload.starts_at,
        duration_minutes=payload.duration_minutes,
        user_id=user.id,
    )
    slot.status = SlotStatus.booked
    price_per_person = math.ceil(slot.price / payload.capacity)
    booking = Booking(
        organizer_id=user.id,
        venue_id=venue.id,
        time_slot_id=slot.id,
        total_price=slot.price,
        players_count=payload.capacity,
        share_price=price_per_person,
        payment_mode=PaymentMode.split,
        status=(
            BookingStatus.collecting_shares
            if payload.capacity > 1
            else BookingStatus.confirmed
        ),
        invite_token=new_invite_token("booking"),
        expires_at=(
            utcnow() + timedelta(hours=settings.split_collection_hours)
            if payload.capacity > 1
            else None
        ),
    )
    session.add(booking)
    await session.flush()
    game = Game(
        organizer_id=user.id,
        sport_id=sport.id,
        booking_id=booking.id,
        capacity=payload.capacity,
        type=payload.type,
        gender_filter=payload.gender_filter,
        price_per_person=price_per_person,
        invite_token=new_invite_token("game"),
        participants=[],
    )
    session.add(game)
    await session.flush()
    participant = GameParticipant(
        game_id=game.id,
        user_id=user.id,
        status=ParticipantStatus.joined,
    )
    session.add(participant)
    await session.flush()
    game.booking = booking
    game.participants.append(participant)
    await create_participant_share(
        session,
        game=game,
        user=user,
        participant=participant,
    )
    await session.commit()
    saved = await load_game(session, game.id)
    return game_read(saved)


@router.get("/{game_id}", response_model=GameRead)
async def get_game(game_id: UUID, session: AsyncSession = Depends(get_session)) -> GameRead:
    game = await load_game(session, game_id)
    if game is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="game not found")
    return game_read(game)


@router.post("/{game_id}/join", response_model=GameRead, status_code=status.HTTP_201_CREATED)
async def join_game(
    game_id: UUID,
    payload: GameJoinIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> GameRead:
    game = await load_game(session, game_id)
    if game is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="game not found")
    ensure_gender_allowed(game, user)
    if game.type == GameType.closed and payload.invite_token != game.invite_token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid invite token")

    existing = next((participant for participant in game.participants if participant.user_id == user.id), None)
    if existing is not None:
        return game_read(game)

    if len(active_participants(game)) >= game.capacity:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="game is full")

    participant = GameParticipant(
        game_id=game.id,
        user_id=user.id,
        status=(
            ParticipantStatus.pending_approval
            if game.type == GameType.approval
            else ParticipantStatus.joined
        ),
    )
    game.participants.append(participant)
    session.add(participant)
    await session.flush()

    if game.type != GameType.approval:
        await create_participant_share(
            session,
            game=game,
            user=user,
            participant=participant,
        )
    refresh_game_status(game)

    await session.commit()
    saved = await load_game(session, game.id)
    return game_read(saved)


@router.post("/{game_id}/participants/{participant_id}/approve", response_model=GameRead)
async def approve_game_participant(
    game_id: UUID,
    participant_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> GameRead:
    game = await load_game(session, game_id)
    if game is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="game not found")
    if game.organizer_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="only organizer can approve participants")
    participant = next((item for item in game.participants if item.id == participant_id), None)
    if participant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="participant not found")
    if participant.status != ParticipantStatus.pending_approval:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="participant is not pending approval")
    if len(active_participants(game)) > game.capacity:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="game is full")

    participant_user = await session.get(User, participant.user_id)
    await create_participant_share(
        session,
        game=game,
        user=participant_user,
        participant=participant,
    )
    refresh_game_status(game)
    await session.commit()
    saved = await load_game(session, game.id)
    return game_read(saved)


@router.post("/{game_id}/participants/{participant_id}/reject", response_model=GameRead)
async def reject_game_participant(
    game_id: UUID,
    participant_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> GameRead:
    game = await load_game(session, game_id)
    if game is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="game not found")
    if game.organizer_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="only organizer can reject participants")
    participant = next((item for item in game.participants if item.id == participant_id), None)
    if participant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="participant not found")
    participant.status = ParticipantStatus.rejected
    await session.commit()
    saved = await load_game(session, game.id)
    return game_read(saved)
