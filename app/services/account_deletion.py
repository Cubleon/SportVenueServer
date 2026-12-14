from sqlalchemy import delete, or_, select, update

from app.core.security import utcnow
from app.core.dependencies import lock_account
from app.domain.enums import AccountType, BookingStatus, ParticipantStatus, ShareStatus
from app.models import (
    Booking, BookingShare, EmailAuthChallenge, Game, GameParticipant, Notification,
    PhoneCallChallenge, RefreshToken, SlotLock, User, Venue,
)
from app.services import payments


async def delete_player_account(session, user):
    from fastapi import HTTPException
    if user.account_type != AccountType.player:
        raise HTTPException(403, "Удаление аккаунта клуба или модератора выполняется через поддержку")
    await lock_account(session, user, deleting=True)
    # Acquire all catalogue locks in a stable order before anonymizing identity.
    # A released place must not race another player's join or a timer.
    ids = list(await session.scalars(select(Booking.id).join(Booking.venue).where(or_(
        Booking.organizer_id == user.id, Booking.shares.any(BookingShare.user_id == user.id),
        Booking.game.has(Game.participants.any(GameParticipant.user_id == user.id)),
    )).order_by(Venue.club_id, Venue.id, Booking.id)))
    for booking_id in ids:
        booking = await payments.locked_booking(session, booking_id)
        if booking.time_slot.ends_at <= payments.payment_now(booking):
            continue
        if booking.organizer_id == user.id:
            await payments.close_booking(session, booking, BookingStatus.cancelled, actor_id=user.id)
        else:
            for share in booking.shares:
                if share.user_id != user.id:
                    continue
                if share.status in payments.RELEASABLE:
                    payments.transition_share(session, share, ShareStatus.open, actor_id=user.id)
                    share.user_id = None
                    share.user = None
                    share.claimed_at = None
                    share.payer_name = share.note = None
                elif share.status in payments.MONEY:
                    payments.queue_refund(session, share, actor_id=user.id)
                    payments.email_event(session, booking, "refund_due")
        if booking.game:
            for participant in booking.game.participants:
                if participant.user_id == user.id:
                    participant.status = ParticipantStatus.cancelled
                    participant.booking_share_id = None
    await session.flush()
    await session.execute(update(BookingShare).where(BookingShare.user_id == user.id)
                          .values(payer_name=None, note=None))
    await session.execute(update(RefreshToken).where(RefreshToken.user_id == user.id,
        RefreshToken.revoked_at.is_(None)).values(revoked_at=utcnow()))
    await session.execute(delete(SlotLock).where(SlotLock.user_id == user.id))
    await session.execute(delete(Notification).where(Notification.user_id == user.id))
    if user.phone:
        await session.execute(delete(PhoneCallChallenge).where(PhoneCallChallenge.phone == user.phone))
    if user.email:
        await session.execute(delete(EmailAuthChallenge).where(EmailAuthChallenge.email == user.email))
    for field in ["phone", "email", "login", "password_hash", "name", "last_name", "middle_name", "avatar_url", "birth_date", "gender",
                  "city_id", "geo_lat", "geo_lng", "club_name", "club_login", "club_password_hash",
                  "moderator_login", "moderator_password_hash"]:
        setattr(user, field, None)
    user.preferred_sports = []
    user.is_payment_admin = False
    user.show_public_profile = False
    user.deleted_at = utcnow()
    await session.commit()
