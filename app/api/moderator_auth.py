"""Password sign-in for moderator accounts issued by an administrator."""
import asyncio
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    create_access_token, create_refresh_token, hash_club_password,
    utcnow, verify_club_password,
)
from app.db.session import get_session
from app.domain.enums import AccountType
from app.models import ModeratorLoginAttempt, RefreshToken, User
from app.schemas import ClubLoginIn, TokenPair

router = APIRouter(prefix="/auth/moderator", tags=["auth"])
# Unknown logins perform the same costly verification as known accounts.
_DUMMY_PASSWORD_HASH = hash_club_password("dummy-moderator-password-no-account")


@router.post("/login", response_model=TokenPair)
async def login_moderator(
    payload: ClubLoginIn, request: Request, session: AsyncSession = Depends(get_session),
) -> TokenPair:
    client_ip = request.client.host if request.client else None
    # Keep the same ordering for all requests across workers.
    for key in ([f"moderator-login-ip:{client_ip}"] if client_ip else []) + [f"moderator-login:{payload.login}"]:
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
    now = utcnow()
    limits = [(ModeratorLoginAttempt.login == payload.login, 60, 5),
              (ModeratorLoginAttempt.login == payload.login, 3600, 30)]
    if client_ip:
        limits += [(ModeratorLoginAttempt.client_ip == client_ip, 60, 20),
                   (ModeratorLoginAttempt.client_ip == client_ip, 3600, 100)]
    for identity, seconds, maximum in limits:
        failures = await session.scalar(select(func.count()).select_from(ModeratorLoginAttempt).where(
            identity, ModeratorLoginAttempt.created_at > now - timedelta(seconds=seconds),
        ))
        if failures >= maximum:
            raise HTTPException(status_code=429, detail="too many moderator login attempts",
                                headers={"Retry-After": str(seconds)})
    user = await session.scalar(select(User).where(
        User.moderator_login == payload.login, User.account_type == AccountType.moderator,
    ))
    encoded = user.moderator_password_hash if user is not None and user.moderator_password_hash else _DUMMY_PASSWORD_HASH
    verified = await asyncio.to_thread(verify_club_password, payload.password, encoded)
    if user is None or not user.moderator_password_hash or not verified:
        session.add(ModeratorLoginAttempt(login=payload.login, client_ip=client_ip, created_at=now))
        await session.commit()
        raise HTTPException(status_code=401, detail="invalid moderator login or password")
    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=refresh_expires_at))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)
