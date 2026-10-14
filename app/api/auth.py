from datetime import timedelta
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select, text, update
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
from app.core.config import settings
from app.models import PhoneCallChallenge, RefreshToken, User
from app.schemas import (
    PhoneCallStartIn,
    PhoneCallStartOut,
    PhoneCallStatusIn,
    PhoneCallStatusOut,
    RefreshTokenIn,
    TokenPair,
)
from app.services.sms_ru import CallStatus, SmsRuError, get_call_status, request_call_check

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/call/start", response_model=PhoneCallStartOut, status_code=status.HTTP_201_CREATED)
async def start_phone_call(
    payload: PhoneCallStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PhoneCallStartOut:
    if not payload.consent_accepted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="personal data consent is required")
    try:
        phone = normalize_phone(payload.phone)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    # Serialize starts for one phone across API workers, including provider I/O.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:phone))"), {"phone": phone}
    )
    now = utcnow()
    recent = await session.scalar(
        select(PhoneCallChallenge.id).where(
            PhoneCallChallenge.phone == phone,
            PhoneCallChallenge.created_at > now - timedelta(seconds=60),
        ).limit(1)
    )
    if recent is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="please wait before starting another call check",
            headers={"Retry-After": "60"},
        )

    client_ip = request.client.host if request.client else None
    try:
        check = await request_call_check(phone.removeprefix("+"), client_ip)
    except SmsRuError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    challenge_id = uuid.uuid4()
    # SMS.RU accepts a call for at most five minutes, including request time.
    expires_at = now + timedelta(minutes=min(5, max(1, settings.phone_challenge_minutes)))
    await session.execute(
        update(PhoneCallChallenge)
        .where(
            PhoneCallChallenge.phone == phone,
            PhoneCallChallenge.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    session.add(
        PhoneCallChallenge(
            id=challenge_id,
            phone=phone,
            provider_check_id=check.check_id,
            expires_at=expires_at,
            created_at=now,
        )
    )
    await session.commit()
    return PhoneCallStartOut(
        challenge_id=challenge_id,
        expires_at=expires_at,
        call_phone=check.call_phone,
        call_phone_pretty=check.call_phone_pretty,
    )


@router.post("/call/status", response_model=PhoneCallStatusOut)
async def check_phone_call(
    payload: PhoneCallStatusIn,
    session: AsyncSession = Depends(get_session),
) -> PhoneCallStatusOut:
    challenge = await session.scalar(
        select(PhoneCallChallenge)
        .where(PhoneCallChallenge.id == payload.challenge_id)
        .with_for_update()
    )
    now = utcnow()
    if challenge is None or challenge.consumed_at is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="challenge is invalid")
    if challenge.expires_at <= now:
        challenge.consumed_at = now
        await session.commit()
        return PhoneCallStatusOut(status=CallStatus.expired)

    try:
        call_status = await get_call_status(challenge.provider_check_id)
    except SmsRuError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    now = utcnow()
    if call_status == CallStatus.expired or challenge.expires_at <= now:
        challenge.consumed_at = now
        await session.commit()
        return PhoneCallStatusOut(status=CallStatus.expired)
    if call_status == CallStatus.pending:
        return PhoneCallStatusOut(status=CallStatus.pending)

    challenge.consumed_at = now
    user = await session.scalar(select(User).where(User.phone == challenge.phone))
    if user is None:
        user = User(phone=challenge.phone, city_id="moscow")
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
    return PhoneCallStatusOut(
        status=CallStatus.confirmed,
        tokens=TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at),
    )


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
