from datetime import timedelta
import hmac
import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, create_refresh_token, hash_secret, normalize_email, utcnow
from app.db.session import get_session
from app.domain.enums import AccountType
from app.models import EmailAuthChallenge, RefreshToken, User
from app.schemas import EmailStartIn, EmailStartOut, EmailVerifyIn, TokenPair
from app.services.email import EmailDeliveryError, send_login_code
from app.core.dependencies import get_optional_current_user
from app.services.player_accounts import mark_verified, registered_player

router = APIRouter(prefix="/auth/email", tags=["auth"])


async def _lock(session: AsyncSession, key: str) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"email:{key}"}
    )


@router.post("/start", response_model=EmailStartOut, status_code=status.HTTP_201_CREATED)
async def start_email_login(
    payload: EmailStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user: User | None = Depends(get_optional_current_user),
) -> EmailStartOut:
    if payload.account_type != AccountType.player:
        raise HTTPException(status_code=403, detail="use issued club login and password")
    if not payload.consent_accepted:
        raise HTTPException(status_code=400, detail="personal data consent is required")
    # Without login SMTP no code can ever be sent: answer before any lock or
    # account lookup, so an unconfigured install does not reveal addresses.
    host, _, username, password = settings.login_smtp
    if not host or not username or not password.strip():
        raise HTTPException(status_code=503, detail="email delivery is not configured")
    email = normalize_email(payload.email)
    client_ip = request.client.host if request.client else None
    # Serialize each IP before its mailbox: limits hold across API workers.
    if client_ip:
        await _lock(session, f"ip:{client_ip}")
    await _lock(session, email)
    # A signed-in owner may request a code to verify their own unverified address.
    owner_id = current_user.id if current_user else None
    player = await registered_player(session, User.email, email, owner_id=owner_id)
    verifying = player.email_verified_at is None
    now = utcnow()
    limits = [
        (EmailAuthChallenge.email == email, 60, 1),
        (EmailAuthChallenge.email == email, 3600, 10),
    ]
    if client_ip:
        limits.extend([
            (EmailAuthChallenge.client_ip == client_ip, 60, 5),
            (EmailAuthChallenge.client_ip == client_ip, 3600, 30),
        ])
    for identity, seconds, maximum in limits:
        count = await session.scalar(
            select(func.count()).select_from(EmailAuthChallenge).where(
                identity, EmailAuthChallenge.created_at > now - timedelta(seconds=seconds)
            )
        )
        if count >= maximum:
            raise HTTPException(
                status_code=429, detail="email code requests are too frequent",
                headers={"Retry-After": str(seconds)},
            )

    challenge_id = uuid.uuid4()
    code = f"{secrets.randbelow(1_000_000):06d}"
    minutes = min(10, max(1, settings.email_challenge_minutes))
    expires_at = now + timedelta(minutes=minutes)
    challenge = EmailAuthChallenge(
        id=challenge_id, email=email, client_ip=client_ip, account_type=payload.account_type,
        owner_user_id=player.id if verifying else None,
        code_hash=hash_secret(f"email:{challenge_id}:{code}"),
        expires_at=expires_at, created_at=now,
    )
    session.add(challenge)
    await session.flush()
    try:
        challenge.provider_email_id = await send_login_code(payload.email, code, minutes, challenge_id)
    except EmailDeliveryError as exc:
        # Failed attempts count towards send limits, but leave older codes valid.
        challenge.consumed_at = utcnow()
        await session.commit()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    await session.execute(
        update(EmailAuthChallenge).where(
            EmailAuthChallenge.email == email,
            EmailAuthChallenge.account_type == payload.account_type,
            EmailAuthChallenge.id != challenge_id,
            EmailAuthChallenge.consumed_at.is_(None),
        ).values(consumed_at=now)
    )
    await session.commit()
    return EmailStartOut(
        challenge_id=challenge_id, expires_at=expires_at,
        resend_available_at=now + timedelta(seconds=60),
    )


@router.post("/verify", response_model=TokenPair)
async def verify_email_code(
    payload: EmailVerifyIn,
    session: AsyncSession = Depends(get_session),
) -> TokenPair:
    email = await session.scalar(
        select(EmailAuthChallenge.email).where(EmailAuthChallenge.id == payload.challenge_id)
    )
    if email is None:
        raise HTTPException(status_code=400, detail="email challenge is invalid")
    # Same lock order as start avoids deadlocks and duplicate account creation.
    await _lock(session, email)
    challenge = await session.scalar(
        select(EmailAuthChallenge).where(EmailAuthChallenge.id == payload.challenge_id).with_for_update()
    )
    now = utcnow()
    if challenge is None or challenge.consumed_at is not None or not challenge.provider_email_id:
        raise HTTPException(status_code=400, detail="email challenge is invalid")
    if challenge.account_type != AccountType.player:
        raise HTTPException(status_code=403, detail="use issued club login and password")
    user = await registered_player(session, User.email, email, owner_id=challenge.owner_user_id)
    if challenge.expires_at <= now:
        challenge.consumed_at = now
        await session.commit()
        raise HTTPException(status_code=410, detail="email challenge has expired")
    maximum = min(10, max(1, settings.email_challenge_max_attempts))
    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_hash, hash_secret(f"email:{challenge.id}:{payload.code}")):
        exhausted = challenge.attempts >= maximum
        if exhausted:
            challenge.consumed_at = now
        await session.commit()
        raise HTTPException(
            status_code=429 if exhausted else 400,
            detail="email code attempts exceeded" if exhausted else "email code is invalid",
        )
    challenge.consumed_at = now
    mark_verified(user, User.email, now)
    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=refresh_expires_at))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)
