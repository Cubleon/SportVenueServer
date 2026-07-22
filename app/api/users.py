from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.dependencies import get_current_user
from app.db.session import get_session
from app.models import Sport, SupportRequest, User
from app.schemas import SupportRequestIn, SupportRequestOut, UserRead, UserUpdateIn
from app.services.serialization import user_read

router = APIRouter(tags=["users"])


@router.get("/me", response_model=UserRead)
async def get_me(user: User = Depends(get_current_user)) -> UserRead:
    return user_read(user)


@router.patch("/me", response_model=UserRead)
async def update_me(
    payload: UserUpdateIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> UserRead:
    for field in [
        "name",
        "last_name",
        "avatar_url",
        "birth_date",
        "gender",
        "city_id",
        "geo_lat",
        "geo_lng",
    ]:
        value = getattr(payload, field)
        if value is not None:
            setattr(user, field, value)

    if payload.preferred_sport_ids is not None:
        sports = list(await session.scalars(select(Sport).where(Sport.id.in_(payload.preferred_sport_ids))))
        if len(sports) != len(set(payload.preferred_sport_ids)):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="unknown sport id")
        user.preferred_sports = sorted(sports, key=lambda item: item.sort_order)

    session.add(user)
    await session.commit()
    refreshed = await session.scalar(
        select(User)
        .options(selectinload(User.preferred_sports))
        .where(User.id == user.id)
    )
    return user_read(refreshed)


@router.post("/support", response_model=SupportRequestOut, status_code=status.HTTP_201_CREATED)
async def create_support_request(
    payload: SupportRequestIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> SupportRequestOut:
    request = SupportRequest(
        user_id=user.id,
        subject=payload.subject,
        message=payload.message,
    )
    session.add(request)
    await session.commit()
    await session.refresh(request)
    return SupportRequestOut(id=request.id, status=request.status, created_at=request.created_at)

