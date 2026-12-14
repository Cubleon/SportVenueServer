"""Password sign-in for club accounts issued by an administrator."""
import asyncio
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    create_access_token, create_refresh_token, hash_club_password,
    utcnow, verify_club_password,
)
from app.db.session import get_session
from app.domain.enums import AccountType
from app.models import ClubLoginAttempt, RefreshToken, User
from app.schemas import ClubLoginIn, TokenPair

router = APIRouter(prefix="/auth/club", tags=["auth"])
# Unknown logins perform the same costly verification as known accounts.
_DUMMY_PASSWORD_HASH = hash_club_password("dummy-club-password-no-account")


@router.post("/login", response_model=TokenPair)
async def login_club(
    payload: ClubLoginIn, request: Request, session: AsyncSession = Depends(get_session),
) -> TokenPair:
    client_ip, now = await check_login_limits(payload, request, session)
    user = await session.scalar(select(User).where(
        User.club_login == payload.login, User.account_type == AccountType.club,
    ))
    encoded = user.club_password_hash if user is not None and user.club_password_hash else _DUMMY_PASSWORD_HASH
    verified = await asyncio.to_thread(verify_club_password, payload.password, encoded)
    if user is None or not user.club_password_hash or not verified:
        session.add(ClubLoginAttempt(login=payload.login, client_ip=client_ip, created_at=now))
        await session.commit()
        raise HTTPException(status_code=401, detail="invalid club login or password")
    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=refresh_expires_at))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)


async def check_login_limits(
    payload: ClubLoginIn, request: Request, session: AsyncSession,
) -> tuple[str | None, datetime]:
    client_ip = request.client.host if request.client else None
    # Keep the same ordering for all requests across workers.
    for key in ([f"club-login-ip:{client_ip}"] if client_ip else []) + [f"club-login:{payload.login}"]:
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
    now = utcnow()
    limits = [(ClubLoginAttempt.login == payload.login, 60, 5),
              (ClubLoginAttempt.login == payload.login, 3600, 30)]
    if client_ip:
        limits += [(ClubLoginAttempt.client_ip == client_ip, 60, 20),
                   (ClubLoginAttempt.client_ip == client_ip, 3600, 100)]
    for identity, seconds, maximum in limits:
        failures = await session.scalar(select(func.count()).select_from(ClubLoginAttempt).where(
            identity, ClubLoginAttempt.created_at > now - timedelta(seconds=seconds),
        ))
        if failures >= maximum:
            raise HTTPException(status_code=429, detail="too many club login attempts",
                                headers={"Retry-After": str(seconds)})
    return client_ip, now
