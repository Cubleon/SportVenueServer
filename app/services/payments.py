"""Manual SBP pilot. Every booking mutation holds the Club → Venue lock."""
from datetime import timedelta
import secrets
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.core.config import settings
from app.core.security import utcnow
from app.domain.enums import (
    BookingStatus, ClubBookingStatus, GameStatus, GameType, Gender, GenderFilter, ParticipantStatus,
    PaymentMode, ShareStatus, SlotStatus,
)
from app.models import AuditLog, BookingShare, GameParticipant, Notification, PaymentEmailEvent
from app.services.slots import lock_venue_record
from app.services.workflows import load_booking, matches_booking_invite

ACTIVE = {BookingStatus.collecting_shares, BookingStatus.awaiting_confirmation}
TERMINAL = {BookingStatus.cancelled, BookingStatus.expired}
MONEY = {ShareStatus.paid, ShareStatus.pending_confirmation}
RELEASABLE = {ShareStatus.unpaid, ShareStatus.not_found}


def payment_now(booking):
    # Older demo venues encode Moscow wall time with a UTC suffix. Managed
    # club schedules use actual UTC. Never shift the stored starts_at/deadline.
    return utcnow() + (timedelta() if booking.venue.managed_schedule else timedelta(hours=3))


def split_amounts(total: int, count: int) -> list[int]:
    base, remainder = divmod(total, count)
    if base < 1:
        raise HTTPException(422, "Стоимость брони слишком мала для такого числа долей")
    return [base + remainder, *([base] * (count - 1))]


def set_booking_terms(booking, venue, slot):
    booking.free_cancel_until = slot.starts_at - timedelta(hours=venue.club.free_cancel_hours)
    if venue.club.owner_user_id is None and not venue.managed_schedule:
        # Seeded venues are used to exercise payments without a club account.
        booking.club_status = ClubBookingStatus.confirmed
        booking.club_confirmed_at = utcnow()
        return
    booking.club_status = ClubBookingStatus.pending
    booking.club_response_deadline_at = slot.starts_at - timedelta(minutes=venue.club.confirmation_cutoff_minutes)
    if payment_now(booking) >= booking.club_response_deadline_at:
        raise HTTPException(409, "Срок подтверждения брони клубом прошёл")


async def new_codes(session, count):
    # A DB lock plus the unique index protects allocation across API workers.
    # Codes are never reused, which is stricter than the pilot's 30-day rule.
    await session.execute(text("SELECT pg_advisory_xact_lock(739241806)"))
    used = set(await session.scalars(select(BookingShare.code)))
    codes = []
    for digits in (4, 5):
        pool = [f"SV-{number:0{digits}d}" for number in range(10 ** digits)
                if f"SV-{number:0{digits}d}" not in used]
        while pool and len(codes) < count:
            index = secrets.randbelow(len(pool))
            codes.append(pool[index])
            pool[index] = pool[-1]
            pool.pop()
        if len(codes) == count:
            return codes
    raise HTTPException(503, "Коды оплаты временно закончились")


async def create_shares(session, booking, organizer):
    amounts = split_amounts(booking.total_price,
                            booking.players_count if booking.payment_mode == PaymentMode.split else 1)
    codes = await new_codes(session, len(amounts))
    booking.shares = [BookingShare(
        booking_id=booking.id, position=index, amount=amount, code=codes[index],
        user_id=organizer.id if index == 0 else None,
        user=organizer if index == 0 else None,
        status=ShareStatus.unpaid if index == 0 else ShareStatus.open,
    ) for index, amount in enumerate(amounts)]
    session.add_all(booking.shares)
    await session.flush()


async def notify(session, user_id, kind, title, body, *, booking, key):
    if user_id is None:
        return
    await session.execute(insert(Notification).values(
        user_id=user_id, event_key=f"{key}:{user_id}", type=kind, title=title, body=body,
        booking_id=booking.id, game_id=booking.game.id if booking.game else None,
    ).on_conflict_do_nothing(index_elements=[Notification.event_key]))


def audit(session, share, old_status, *, actor_id=None, note=None, action="share.transition"):
    session.add(AuditLog(actor_user_id=actor_id, action=action, entity_type="booking_share",
        entity_id=str(share.id), payload={"booking_id": str(share.booking_id),
            "from_status": old_status.value if old_status else None,
            "to_status": share.status.value, "note": note}))


def transition_share(session, share, target, *, actor_id=None, note=None):
    old = share.status
    share.status = target
    audit(session, share, old, actor_id=actor_id, note=note)


def email_event(session, booking, kind, share=None):
    session.add(PaymentEmailEvent(booking_id=booking.id, event_type=kind,
                                 share_id=share.id if share else None))


async def close_booking(session, booking, target, *, actor_id=None):
    if booking.status in TERMINAL:
        return
    late_organizer_cancel = (
        target == BookingStatus.cancelled and actor_id == booking.organizer_id
        and booking.status == BookingStatus.confirmed and is_late_cancellation(booking)
    )
    booking.status = target
    booking.expires_at = None
    booking.time_slot.status = SlotStatus.free
    has_refunds = False
    for share in booking.shares:
        if share.status in MONEY:
            queue_refund(session, share, actor_id=actor_id, assess_expenses=(
                late_organizer_cancel and share.user_id == booking.organizer_id))
            has_refunds = True
    if booking.game:
        booking.game.status = GameStatus.cancelled
        for participant in booking.game.participants:
            if participant.status in {ParticipantStatus.joined, ParticipantStatus.pending}:
                await notify(session, participant.user_id, "game_cancelled", "Игру отменили",
                    f"Игра на площадке «{booking.venue.name}» отменена.", booking=booking,
                    key=f"game_cancelled:{booking.id}")
    for user_id in {s.user_id for s in booking.shares if s.user_id}:
        await notify(session, user_id, "booking_cancelled", "Бронь отменена",
            f"Бронь площадки «{booking.venue.name}» отменена. Деньги по оплаченным долям будут возвращены.",
            booking=booking, key=f"booking_cancelled:{booking.id}")
    if has_refunds or target == BookingStatus.expired:
        email_event(session, booking, "refund_due")


def is_late_cancellation(booking):
    return booking.free_cancel_until is not None and payment_now(booking) > booking.free_cancel_until


def queue_refund(session, share, *, actor_id=None, assess_expenses=False):
    if assess_expenses:
        deadline = utcnow().astimezone(ZoneInfo("Europe/Moscow")) + timedelta(days=1)
        while (deadline.date() in settings.club_non_working_dates
               or (deadline.weekday() >= 5 and deadline.date() not in settings.club_working_dates)):
            deadline += timedelta(days=1)
        share.expense_report_until = deadline
    else:
        share.refund_amount = share.amount
    transition_share(session, share, ShareStatus.refund_due, actor_id=actor_id)


def set_refund_amount(session, booking, share, amount, *, actor_id=None, expenses=None):
    share.refund_amount = amount
    session.add(AuditLog(actor_user_id=actor_id, action="share.refund_amount",
        entity_type="booking_share", entity_id=str(share.id),
        payload={"booking_id": str(booking.id), "refund_amount": amount, "expenses": expenses}))
    email_event(session, booking, "refund_due", share)


async def refuse_share(session, booking, share, user):
    if share.user_id != user.id or booking.organizer_id == user.id:
        raise HTTPException(403, "Отказ доступен участнику, который оплатил эту долю")
    if share.released_for_refund:
        return
    if (share.status != ShareStatus.paid or booking.status in TERMINAL
            or payment_now(booking) >= booking.time_slot.starts_at):
        raise HTTPException(409, "Отказ от этой доли недоступен")

    share.released_for_refund = True
    queue_refund(session, share, actor_id=user.id, assess_expenses=is_late_cancellation(booking))
    code, = await new_codes(session, 1)
    replacement = BookingShare(booking_id=booking.id, position=share.position,
                               amount=share.amount, code=code, status=ShareStatus.open)
    booking.shares.append(replacement)
    session.add(replacement)
    remove_game_participant(booking, user.id)
    if booking.status in {BookingStatus.confirmed, BookingStatus.awaiting_confirmation}:
        booking.status = BookingStatus.collecting_shares
        booking.expires_at = booking.deadline_at
        if booking.game:
            booking.game.status = GameStatus.collecting
    email_event(session, booking, "refund_due", share)
    await reconcile_booking(session, booking)


async def reconcile_booking(session, booking):
    for share in booking.shares:
        if (share.status == ShareStatus.refund_due and share.refund_amount is None
                and share.expense_report_until and utcnow() >= share.expense_report_until):
            set_refund_amount(session, booking, share, share.amount)
    if booking.status not in ACTIVE:
        return
    now = payment_now(booking)
    if booking.club_status == ClubBookingStatus.pending and now >= booking.club_response_deadline_at:
        booking.club_status = ClubBookingStatus.rejected
        await close_booking(session, booking, BookingStatus.cancelled)
        return
    shares = [share for share in booking.shares if not share.released_for_refund]
    if shares and all(share.status == ShareStatus.paid for share in shares):
        if booking.club_status == ClubBookingStatus.pending:
            booking.status = BookingStatus.awaiting_confirmation
            booking.expires_at = booking.club_response_deadline_at
        else:
            booking.status = BookingStatus.confirmed
            booking.expires_at = None
            if booking.game:
                booking.game.status = GameStatus.confirmed
            email_event(session, booking, "confirmed")
    elif now >= booking.deadline_at:
        if (any(s.status not in {ShareStatus.paid, ShareStatus.pending_confirmation} for s in shares)
                or now >= booking.time_slot.starts_at - timedelta(hours=1)):
            await close_booking(session, booking, BookingStatus.expired)
        else:
            booking.status = BookingStatus.awaiting_confirmation
    elif now >= booking.deadline_at - timedelta(hours=4):
        unpaid = {s.user_id for s in shares if s.status in RELEASABLE and s.user_id}
        for user_id in unpaid | {booking.organizer_id}:
            await notify(session, user_id, "pay_reminder", "Срок оплаты скоро закончится",
                f"Проверьте оплату брони «{booking.venue.name}»: до срока осталось менее 4 часов.",
                booking=booking, key=f"pay_reminder:{booking.id}")


async def locked_booking(session, booking_id):
    booking = await load_booking(session, booking_id)
    if booking is None:
        raise HTTPException(404, "Бронь не найдена")
    await lock_venue_record(session, booking.venue_id)
    booking = await load_booking(session, booking_id, populate_existing=True)
    await reconcile_booking(session, booking)
    # Timer effects must survive a later rejected/invalid action, while the
    # reservation lock remains held. Callers commit before returning errors.
    return booking


async def require_joinable(session, booking):
    if payment_now(booking) >= booking.deadline_at:
        await session.commit()
        raise HTTPException(409, "deadline passed")
    if (booking.status in TERMINAL or booking.venue.deleted_at is not None
            or booking.venue.club.deleted_at is not None):
        await session.commit()
        raise HTTPException(409, "Игру отменили" if booking.game else "Бронь отменена")


def ensure_gender_allowed(game, user):
    if ((game.gender_filter == GenderFilter.men and user.gender not in {None, Gender.male})
            or (game.gender_filter == GenderFilter.women and user.gender not in {None, Gender.female})):
        raise HTTPException(409, "Эта игра только для мужчин" if game.gender_filter == GenderFilter.men
                            else "Эта игра только для женщин")


async def assign_share(session, booking, user):
    if any(s.user_id == user.id and not s.released_for_refund for s in booking.shares):
        raise HTTPException(409, "already in booking")
    share = next((s for s in sorted(booking.shares, key=lambda s: s.position)
                  if s.status == ShareStatus.open), None)
    if share is None:
        raise HTTPException(409, "game is full" if booking.game else "no open shares")
    share.user_id = user.id
    share.user = user
    transition_share(session, share, ShareStatus.unpaid, actor_id=user.id)
    return share


async def join_game_booking(session, booking, user, *, invite_token=None, via_booking=False):
    game = booking.game
    if (via_booking or game.type == GameType.closed) and not matches_booking_invite(booking, invite_token):
        raise HTTPException(403, "Неверная ссылка приглашения")
    await require_joinable(session, booking)
    ensure_gender_allowed(game, user)
    existing = next((p for p in game.participants if p.user_id == user.id), None)
    if existing and existing.status in {ParticipantStatus.joined, ParticipantStatus.pending}:
        if via_booking:
            raise HTTPException(409, "already in booking")
        return
    joined = sum(p.status == ParticipantStatus.joined for p in game.participants)
    if joined >= game.capacity:
        raise HTTPException(409, "game is full")
    participant = existing
    if participant is None:
        participant = GameParticipant(game_id=game.id, user_id=user.id, user=user)
        game.participants.append(participant)
        session.add(participant)
    participant.joined_at = utcnow()
    participant.booking_share_id = None
    # Booking links cannot bypass approval games.
    if game.type == GameType.approval:
        participant.status = ParticipantStatus.pending
        await session.flush()
        await notify(session, game.organizer_id, "new_request", "Новая заявка в игру",
            f"Игрок хочет присоединиться к игре на площадке «{booking.venue.name}».",
            booking=booking, key=f"new_request:{participant.id}:{participant.joined_at.isoformat()}")
    else:
        if booking.payment_mode == PaymentMode.split:
            share = await assign_share(session, booking, user)
            participant.booking_share_id = share.id
        participant.status = ParticipantStatus.joined


async def release_share(session, booking, share, user):
    if share.user_id != user.id or booking.organizer_id == user.id:
        raise HTTPException(403, "Организатор может только отменить бронь целиком" if booking.organizer_id == user.id
                            else "Это доля другого игрока")
    if share.status not in RELEASABLE:
        raise HTTPException(409, "share is paid, cancel instead")
    if booking.status in TERMINAL:
        raise HTTPException(409, "Бронь отменена")
    transition_share(session, share, ShareStatus.open, actor_id=user.id)
    share.user_id = None
    share.user = None
    share.payer_name = share.note = None
    share.claimed_at = share.confirmed_at = share.refunded_at = None
    remove_game_participant(booking, user.id)


def remove_game_participant(booking, user_id):
    if booking.game:
        for participant in booking.game.participants:
            if participant.user_id == user_id:
                participant.status = ParticipantStatus.cancelled
                participant.booking_share_id = None


async def process_due_bookings(sessions):
    from app.models import Booking
    async with sessions() as session:
        ids = list(await session.scalars(select(Booking.id).where(
            Booking.status.in_(ACTIVE) | Booking.shares.any(
                (BookingShare.status == ShareStatus.refund_due)
                & BookingShare.refund_amount.is_(None)
                & (BookingShare.expense_report_until <= utcnow())
            ))))
    for booking_id in ids:
        async with sessions() as session:
            await locked_booking(session, booking_id)
            await session.commit()
