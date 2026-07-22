from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_secret,
    normalize_phone,
    utcnow,
)
from app.db.session import get_session
from app.models import RefreshToken, User
from app.schemas import PhoneLoginIn, RefreshTokenIn, TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenPair)
async def login(payload: PhoneLoginIn, session: AsyncSession = Depends(get_session)) -> TokenPair:
    if not payload.consent_accepted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="personal data consent is required")
    try:
        phone = normalize_phone(payload.phone)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    user = await session.scalar(select(User).where(User.phone == phone))
    if user is None:
        user = User(phone=phone, city_id="moscow")
        session.add(user)
        await session.flush()

    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=refresh_expires_at,
        )
    )
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)


@router.post("/refresh", response_model=TokenPair)
async def refresh_tokens(payload: RefreshTokenIn, session: AsyncSession = Depends(get_session)) -> TokenPair:
    try:
        decoded = decode_token(payload.refresh_token, "refresh")
    except TokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token") from exc

    token_hash = hash_secret(payload.refresh_token)
    token_row = await session.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
        )
        .with_for_update()
    )
    now = utcnow()
    if token_row is None or token_row.expires_at <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="refresh token expired")

    token_row.revoked_at = now
    access_token, expires_at = create_access_token(decoded["sub"])
    refresh_token, new_hash, refresh_expires_at = create_refresh_token(decoded["sub"])
    session.add(
        RefreshToken(
            user_id=token_row.user_id,
            token_hash=new_hash,
            expires_at=refresh_expires_at,
        )
    )
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)
