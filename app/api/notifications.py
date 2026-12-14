from fastapi import APIRouter, Depends, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.security import utcnow
from app.db.session import get_session
from app.models import Notification, User
from app.schemas import NotificationRead

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationRead])
async def list_notifications(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    return list(await session.scalars(select(Notification).where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(50)))


@router.post("/read-all", status_code=204)
async def read_notifications(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    await session.execute(update(Notification).where(Notification.user_id == user.id,
        Notification.read_at.is_(None)).values(read_at=utcnow()))
    await session.commit()
    return Response(status_code=204)
