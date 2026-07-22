from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domain.enums import BookingStatus, GameStatus, ParticipantStatus
from app.models import Booking, BookingShare, Game, GameParticipant, Venue


def new_invite_token(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


async def load_booking(session: AsyncSession, booking_id) -> Booking | None:
    return await session.scalar(
        select(Booking)
        .options(
            selectinload(Booking.venue).selectinload(Venue.club),
            selectinload(Booking.venue).selectinload(Venue.sports),
            selectinload(Booking.time_slot),
            selectinload(Booking.shares).selectinload(BookingShare.user),
        )
        .where(Booking.id == booking_id)
    )


async def load_game(session: AsyncSession, game_id) -> Game | None:
    return await session.scalar(
        select(Game)
        .options(
            selectinload(Game.booking).selectinload(Booking.venue).selectinload(Venue.club),
            selectinload(Game.booking).selectinload(Booking.venue).selectinload(Venue.sports),
            selectinload(Game.booking).selectinload(Booking.time_slot),
            selectinload(Game.booking).selectinload(Booking.shares),
            selectinload(Game.participants).selectinload(GameParticipant.user),
            selectinload(Game.participants).selectinload(GameParticipant.booking_share),
            selectinload(Game.sport),
        )
        .where(Game.id == game_id)
    )


def active_game_participants(game: Game) -> list[GameParticipant]:
    return [
        participant
        for participant in game.participants
        if participant.status not in {ParticipantStatus.rejected, ParticipantStatus.cancelled}
    ]


def refresh_game_status(game: Game) -> None:
    joined_count = len(
        [
            participant
            for participant in game.participants
            if participant.status == ParticipantStatus.joined
        ]
    )
    if joined_count >= game.capacity:
        game.status = GameStatus.confirmed
        game.booking.status = BookingStatus.confirmed
        game.booking.expires_at = None
