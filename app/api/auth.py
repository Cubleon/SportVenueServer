from datetime import timedelta
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert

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
from app.domain.enums import AccountType
from app.models import PhoneCallChallenge, RefreshToken, User
from app.schemas import (
    DevAuthIn,
    PhoneCallStartIn,
    PhoneCallStartOut,
    PhoneCallStatusIn,
    PhoneCallStatusOut,
    RefreshTokenIn,
    TokenPair,
)
from app.services.sms_ru import CallStatus, SmsRuError, get_call_status, request_call_check
from app.core.dependencies import get_optional_current_user
from app.services.player_accounts import mark_verified, registered_player

router = APIRouter(prefix="/auth", tags=["auth"])

# A dedicated identity, never an existing account selected by phone or email.
DEV_USER_ID = uuid.UUID("b0514411-bdb5-46dc-b5c6-0b93ef1e33d9")
DEV_CLUB_USER_ID = uuid.UUID("d9f274b4-5c18-48c4-8997-720080efb9b0")
DEV_PAYMENT_ADMIN_USER_ID = uuid.UUID("9eef7eb5-dcf1-4f2c-99fb-5dc36fa15551")


@router.post("/dev/payment-admin", response_model=TokenPair)
async def developer_payment_admin_login(session: AsyncSession = Depends(get_session)) -> TokenPair:
    if not settings.allow_dev_auth:
        raise HTTPException(status_code=404, detail="Not Found")
    await session.execute(insert(User).values(id=DEV_PAYMENT_ADMIN_USER_ID,
        account_type=AccountType.player, name="Администратор оплат (тест)", is_payment_admin=True)
        .on_conflict_do_nothing(index_elements=[User.id]))
    user = await session.get(User, DEV_PAYMENT_ADMIN_USER_ID)
    if user.deleted_at is not None or not user.is_payment_admin:
        raise HTTPException(403, "Тестовый администратор отключён")
    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=refresh_expires_at))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)


@router.post("/dev", response_model=TokenPair)
async def developer_login(
    session: AsyncSession = Depends(get_session), payload: DevAuthIn | None = None,
) -> TokenPair:
    if not settings.allow_dev_auth:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    account_type = payload.account_type if payload else AccountType.player
    if account_type != AccountType.player:
        raise HTTPException(status_code=403, detail="use issued club login and password")
    user_id = DEV_USER_ID
    deleted = await session.scalar(select(User.deleted_at).where(User.id == user_id))
    if deleted is not None:
        raise HTTPException(403, "Тестовый аккаунт удалён; используйте вход по почте")
    # Concurrent clicks/workers reuse one account without overwriting its profile.
    await session.execute(
        insert(User)
        .values(id=user_id, account_type=account_type, name="Разработчик")
        .on_conflict_do_nothing(index_elements=[User.id])
    )
    access_token, expires_at = create_access_token(str(user_id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user_id))
    session.add(RefreshToken(
        user_id=user_id,
        token_hash=token_hash,
        expires_at=refresh_expires_at,
    ))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)


@router.post("/call/start", response_model=PhoneCallStartOut, status_code=status.HTTP_201_CREATED)
async def start_phone_call(
    payload: PhoneCallStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user: User | None = Depends(get_optional_current_user),
) -> PhoneCallStartOut:
    if payload.account_type != AccountType.player:
        raise HTTPException(status_code=403, detail="use issued club login and password")
    if not payload.consent_accepted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="personal data consent is required")
    try:
        phone = normalize_phone(payload.phone)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    # Without an SMS.RU key no call can ever start (sms_ru._request refuses):
    # answer as it does, before any lock or account lookup, so an unconfigured
    # install does not reveal registered phones.
    if not settings.sms_ru_api_id:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="SMS.RU API key is not configured")

    # Serialize starts for one phone across API workers, including provider I/O.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:phone))"), {"phone": phone}
    )
    # A signed-in owner may start a call to verify their own unverified phone.
    player = await registered_player(session, User.phone, phone,
                                     owner_id=current_user.id if current_user else None)
    verifying = player.phone_verified_at is None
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
            PhoneCallChallenge.account_type == payload.account_type,
        )
        .values(consumed_at=now)
    )
    session.add(
        PhoneCallChallenge(
            id=challenge_id,
            phone=phone,
            account_type=payload.account_type,
            provider_check_id=check.check_id,
            owner_user_id=player.id if verifying else None,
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
    phone = await session.scalar(select(PhoneCallChallenge.phone).where(
        PhoneCallChallenge.id == payload.challenge_id,
    ))
    if phone is not None:
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:phone))"), {"phone": phone})
    challenge = await session.scalar(
        select(PhoneCallChallenge)
        .where(PhoneCallChallenge.id == payload.challenge_id)
        .with_for_update()
    )
    now = utcnow()
    if challenge is None or challenge.consumed_at is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="challenge is invalid")
    if challenge.account_type != AccountType.player:
        raise HTTPException(status_code=403, detail="use issued club login and password")
    user = await registered_player(session, User.phone, challenge.phone, owner_id=challenge.owner_user_id)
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
    mark_verified(user, User.phone, now)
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
    user = await session.get(User, token_row.user_id)
    if user is None or user.deleted_at is not None or str(token_row.user_id) != decoded["sub"]:
        raise HTTPException(status_code=401, detail="invalid refresh token")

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


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(payload: RefreshTokenIn, session: AsyncSession = Depends(get_session)) -> Response:
    try:
        decoded = decode_token(payload.refresh_token, "refresh")
        user_id = uuid.UUID(decoded["sub"])
    except (TokenError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="invalid refresh token") from exc

    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.token_hash == hash_secret(payload.refresh_token),
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
