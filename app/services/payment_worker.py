import asyncio
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.config import settings
from app.core.security import utcnow
from app.db.session import AsyncSessionLocal
from app.domain.enums import ShareStatus
from app.models import PaymentEmailEvent
from app.services.email import send_payment_message
from app.services.payments import process_due_bookings
from app.services.workflows import load_booking

logger = logging.getLogger(__name__)


def email_content(event, booking):
    slot = booking.time_slot
    start, end, deadline = slot.starts_at, slot.ends_at, booking.deadline_at
    if booking.venue.managed_schedule:
        start, end, deadline = (value.astimezone(ZoneInfo("Europe/Moscow")) for value in (start, end, deadline))
    when = f"{start:%d.%m.%Y %H:%M}–{end:%H:%M}"
    organizer = booking.organizer
    shares = [share for share in booking.shares if not share.released_for_refund]
    body = [f"Площадка: {booking.venue.name}", f"Адрес: {booking.venue.club.address}",
        f"Когда: {when} (Москва)", f"Длительность: {int((slot.ends_at - slot.starts_at).total_seconds() // 60)} мин.",
        f"Игроков: {booking.players_count}", f"Полная сумма: {booking.total_price} ₽",
        f"Организатор: {organizer.name or 'Удалённый аккаунт'}, {organizer.phone or 'телефон не указан'}",
        f"Срок оплаты: {deadline:%d.%m.%Y %H:%M} (Москва)",
        f"Подтверждено долей: {sum(s.status == ShareStatus.paid for s in shares)} из {len(shares)}"]
    if event.event_type == "claim":
        share = next(s for s in booking.shares if s.id == event.share_id)
        user = share.user
        name = user.name if user and user.name else "Удалённый аккаунт"
        subject = f"Проверьте оплату: {name}, {share.amount} ₽, код {share.code}"
        body.extend([f"Игрок: {name}, {user.phone if user and user.phone else 'телефон не указан'}",
                     f"Сумма: {share.amount} ₽", f"Код: {share.code}",
                     f"Отправитель в банке: {share.payer_name or 'не указан'}"])
    elif event.event_type == "confirmed":
        subject = f"Бронь собрана: {booking.venue.name}, {when}"
        body.append("Клуб подтвердил время" if booking.club_confirmed_at else "Забронируйте время у клуба")
    else:
        subject = f"Вернуть деньги: {booking.venue.name}, {when}"
        for share in booking.shares:
            if (share.status in {ShareStatus.refund_due, ShareStatus.refunded}
                    and (event.share_id is None or share.id == event.share_id)):
                user = share.user
                amount = (f"{share.refund_amount} ₽" if share.refund_amount is not None
                          else "ожидаются расходы клуба")
                body.append(f"{user.name if user and user.name else 'Удалённый аккаунт'}; "
                    f"{user.phone if user and user.phone else 'телефон не указан'}; {amount}; {share.code}")
    body.append(f"{settings.public_app_url.rstrip('/')}/#/booking/{booking.id}")
    return subject, "\n".join(body)


async def send_pending_emails(sessions=AsyncSessionLocal):
    if not settings.payment_admin_email:
        return
    for _ in range(100):
        async with sessions() as session:
            event = await session.scalar(select(PaymentEmailEvent).where(PaymentEmailEvent.attempted_at.is_(None))
                .order_by(PaymentEmailEvent.created_at, PaymentEmailEvent.id).with_for_update(skip_locked=True).limit(1))
            if event is None:
                return
            booking = await load_booking(session, event.booking_id)
            subject, body = email_content(event, booking)
            event.attempted_at = utcnow()
            # At most one attempt across workers/restarts. SMTP is external:
            # marking before sending avoids duplicated financial notifications.
            await session.commit()
            try:
                await send_payment_message(settings.payment_admin_email, subject, body, event.id)
            except Exception:
                logger.error("Payment email delivery failed for event %s", event.id)
            else:
                event.sent_at = utcnow()
                await session.commit()


async def payment_worker():
    while True:
        try:
            await process_due_bookings(AsyncSessionLocal)
            await send_pending_emails()
        except Exception:
            logger.exception("Payment worker cycle failed")
        await asyncio.sleep(60)
