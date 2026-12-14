from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.security import TokenError, decode_token
from app.db.session import get_session
from app.domain.enums import AccountType
from app.models import User

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
        )
    try:
        payload = decode_token(credentials.credentials, "access")
        user_id = UUID(payload["sub"])
    except (TokenError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid access token",
        ) from exc

    result = await session.scalars(
        select(User)
        .options(selectinload(User.preferred_sports))
        .where(User.id == user_id)
    )
    user = result.first()
    if user is None or user.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="user not found",
        )
    return user



async def get_current_club(user: User = Depends(get_current_user)) -> User:
    if user.account_type != AccountType.club:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="club account required")
    return user


async def lock_account(session: AsyncSession, user: User, *, deleting=False) -> None:
    # Shared locks let concurrent normal requests proceed. Deletion takes the
    # exclusive lock before enumerating bookings, so no late join is missed.
    function = "pg_advisory_xact_lock" if deleting else "pg_advisory_xact_lock_shared"
    await session.execute(text(f"SELECT {function}(hashtextextended(:key, 0))"), {"key": f"account:{user.id}"})
    await session.refresh(user, attribute_names=["deleted_at", "is_payment_admin"])
    if user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="Аккаунт удалён")


async def get_writable_user(user: User = Depends(get_current_user),
                            session: AsyncSession = Depends(get_session)) -> User:
    await lock_account(session, user)
    return user


async def get_payment_admin(user: User = Depends(get_writable_user)) -> User:
    if not user.is_payment_admin:
        raise HTTPException(status_code=403, detail="Доступ только для администратора оплат")
    return user


async def get_current_moderator(user: User = Depends(get_current_user)) -> User:
    if user.account_type != AccountType.moderator:
        raise HTTPException(status_code=403, detail="moderator account required")
    return user


async def get_current_player(user: User = Depends(get_writable_user)) -> User:
    if user.account_type != AccountType.player:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="player account required")
    return user


async def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> User | None:
    if credentials is None:
        return None
    return await get_current_user(credentials, session)
