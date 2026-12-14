from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import get_current_user, get_payment_admin
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import ShareStatus
from app.models import Booking, BookingShare, User
from app.schemas import ShareNoteIn
from app.services import payments

router = APIRouter(tags=["payments"])


def admin_share_read(share, booking):
    user = share.user
    return {
        "share_id": share.id, "code": share.code, "amount": share.amount, "status": share.status,
        "payer_name": share.payer_name, "note": share.note, "claimed_at": share.claimed_at,
        "confirmed_at": share.confirmed_at, "refunded_at": share.refunded_at,
        "refund_amount": share.refund_amount, "expense_report_until": share.expense_report_until,
        "user": {"id": share.user_id, "name": user.name if user else None, "phone": user.phone if user else None},
        "booking": {"id": booking.id, "status": booking.status, "deadline_at": booking.deadline_at},
        "venue": {"id": booking.venue_id, "name": booking.venue.name,
                  "managed_schedule": booking.venue.managed_schedule},
        "starts_at": booking.time_slot.starts_at,
    }


@router.get("/payment-info")
async def payment_info(user: User = Depends(get_current_user)):
    configured = all([settings.payment_sbp_link, settings.payment_qr_payload,
                      settings.payment_recipient_name, settings.payment_bank_name])
    return {"method": "sbp_static" if configured else "test",
        "sbp_link": settings.payment_sbp_link if configured else "",
        "qr_payload": settings.payment_qr_payload if configured else "",
        "recipient_name": settings.payment_recipient_name if configured else "Тестовая оплата",
        "bank_name": settings.payment_bank_name if configured else "",
        "comment_hint": "Укажите код доли в комментарии к переводу"}


@router.get("/admin/shares")
async def list_admin_shares(status: ShareStatus = ShareStatus.pending_confirmation,
                             user: User = Depends(get_payment_admin), session: AsyncSession = Depends(get_session)):
    statement = select(BookingShare.id, BookingShare.booking_id).join(BookingShare.booking).where(BookingShare.status == status)
    statement = statement.order_by(Booking.deadline_at, BookingShare.created_at) if status != ShareStatus.refund_due else statement.order_by(BookingShare.created_at)
    ids = list((await session.execute(statement)).all())
    rows = []
    for share_id, booking_id in ids:
        booking = await payments.locked_booking(session, booking_id)
        share = next(s for s in booking.shares if s.id == share_id)
        if share.status == status:
            rows.append(admin_share_read(share, booking))
        await session.commit()
    return rows


async def admin_transition(session, share_id, user, action, payload):
    booking_id = await session.scalar(select(BookingShare.booking_id).where(BookingShare.id == share_id))
    if booking_id is None:
        raise HTTPException(404, "Доля не найдена")
    booking = await payments.locked_booking(session, booking_id)
    share = next(s for s in booking.shares if s.id == share_id)
    target, sources = {
        "confirm": (ShareStatus.paid, {ShareStatus.pending_confirmation, ShareStatus.not_found, ShareStatus.unpaid}),
        "reject": (ShareStatus.not_found, {ShareStatus.pending_confirmation}),
        "refunded": (ShareStatus.refunded, {ShareStatus.refund_due}),
    }[action]
    if share.status == target:
        await session.commit()
        return admin_share_read(share, booking)
    if share.status not in sources or (action != "refunded" and booking.status in payments.TERMINAL):
        await session.commit()
        raise HTTPException(409, "Действие недоступно для текущего статуса доли")
    if action == "refunded" and share.refund_amount is None:
        await session.commit()
        raise HTTPException(409, "Дождитесь, пока клуб сообщит расходы или истечёт срок")
    note = payload.note.strip() if payload and payload.note else None
    payments.transition_share(session, share, target, actor_id=user.id, note=note)
    share.note = note
    if action == "confirm":
        share.confirmed_at = utcnow()
        await payments.notify(session, share.user_id, "share_confirmed", "Оплата подтверждена",
            f"Подтверждена оплата {share.amount} ₽ по брони «{booking.venue.name}».", booking=booking,
            key=f"share_confirmed:{share.id}")
    elif action == "refunded":
        share.refunded_at = utcnow()
        title = "Деньги возвращены" if share.refund_amount else "Возврат по доле закрыт"
        body = (f"Возвращены {share.refund_amount} ₽ за долю {share.code}." if share.refund_amount
                else f"Расходы клуба покрыли всю сумму доли {share.code}.")
        await payments.notify(session, share.user_id, "refunded", title, body,
                              booking=booking, key=f"refunded:{share.id}")
    await payments.reconcile_booking(session, booking)
    await session.commit()
    return admin_share_read(share, booking)


@router.post("/admin/shares/{share_id}/confirm")
async def confirm_share(share_id: UUID, payload: ShareNoteIn | None = None,
                        user: User = Depends(get_payment_admin), session: AsyncSession = Depends(get_session)):
    return await admin_transition(session, share_id, user, "confirm", payload)


@router.post("/admin/shares/{share_id}/reject")
async def reject_share(share_id: UUID, payload: ShareNoteIn | None = None,
                       user: User = Depends(get_payment_admin), session: AsyncSession = Depends(get_session)):
    return await admin_transition(session, share_id, user, "reject", payload)


@router.post("/admin/shares/{share_id}/refunded")
async def refunded_share(share_id: UUID, payload: ShareNoteIn | None = None,
                         user: User = Depends(get_payment_admin), session: AsyncSession = Depends(get_session)):
    return await admin_transition(session, share_id, user, "refunded", payload)
