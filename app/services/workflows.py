from secrets import compare_digest
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domain.enums import BookingStatus, GameStatus, ParticipantStatus
from app.models import Booking, BookingShare, Game, GameParticipant, Venue


def new_invite_token(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def matches_booking_invite(booking: Booking, invite_token: str | None) -> bool:
    if not invite_token:
        return False
    token = invite_token.encode()
    return compare_digest(token, booking.invite_token.encode()) or (
        booking.game is not None and compare_digest(token, booking.game.invite_token.encode())
    )


async def load_booking(session: AsyncSession, booking_id, *, populate_existing=False) -> Booking | None:
    return await session.scalar(
        select(Booking)
        .options(
            selectinload(Booking.venue).selectinload(Venue.club),
            selectinload(Booking.venue).selectinload(Venue.sports),
            selectinload(Booking.time_slot),
            selectinload(Booking.shares).selectinload(BookingShare.user),
            selectinload(Booking.game).selectinload(Game.participants).selectinload(GameParticipant.user),
        )
        .where(Booking.id == booking_id)
        .execution_options(populate_existing=populate_existing)
    )


async def load_game(session: AsyncSession, game_id, *, populate_existing=False) -> Game | None:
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
        .execution_options(populate_existing=populate_existing)
    )


def active_game_participants(game: Game) -> list[GameParticipant]:
    return [
        participant
        for participant in game.participants
        if participant.status not in {ParticipantStatus.rejected, ParticipantStatus.cancelled}
    ]


def refresh_game_status(game: Game) -> None:
    # Participant count never proves that a bank transfer has arrived.
    if game.booking.status == BookingStatus.confirmed:
        game.status = GameStatus.confirmed
