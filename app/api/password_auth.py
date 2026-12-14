"""A shared password form; account permissions are determined by the server."""
import asyncio
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import auth, club_auth, moderator_auth
from app.core.config import settings
from app.core.security import (
    create_access_token, create_refresh_token, hash_club_password, utcnow, verify_club_password,
)
from app.db.session import get_session
from app.domain.enums import AccountType
from app.models import ClubLoginAttempt, RefreshToken, RegistrationAttempt, User
from app.schemas import ClubLoginIn, RegisterIn, TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])
_DEVELOPER_PASSWORD_HASH = hash_club_password("password")


async def issue_tokens(session, user) -> TokenPair:
    access_token, expires_at = create_access_token(str(user.id))
    refresh_token, token_hash, refresh_expires_at = create_refresh_token(str(user.id))
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=refresh_expires_at))
    await session.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)


@router.post("/register", response_model=TokenPair, status_code=201)
async def register(
    payload: RegisterIn, request: Request, session: AsyncSession = Depends(get_session),
) -> TokenPair:
    if not payload.consent_accepted:
        raise HTTPException(400, "personal data consent is required")
    if not payload.terms_accepted:
        raise HTTPException(400, "Примите условия оферты")
    client_ip = request.client.host if request.client else "unknown"
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                          {"key": f"registration-ip:{client_ip}"})
    now = utcnow()
    for seconds, maximum in [(60, 5), (3600, 30)]:
        count = await session.scalar(select(func.count()).select_from(RegistrationAttempt).where(
            RegistrationAttempt.client_ip == client_ip,
            RegistrationAttempt.created_at > now - timedelta(seconds=seconds),
        ))
        if count >= maximum:
            raise HTTPException(429, "too many registration attempts", headers={"Retry-After": str(seconds)})
    session.add(RegistrationAttempt(client_ip=client_ip, created_at=now))
    # Serialize conflicting identities as well as checking database uniqueness.
    for key in sorted([f"login:{payload.login}", f"phone:{payload.phone}", f"email:{payload.email}"]):
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                              {"key": f"registration:{key}"})
    for condition, detail in [
        (or_(User.login == payload.login, User.club_login == payload.login,
             User.moderator_login == payload.login), "login already registered"),
        ((User.phone == payload.phone) & (User.account_type == AccountType.player), "phone already registered"),
        ((User.email == payload.email) & (User.account_type == AccountType.player), "email already registered"),
    ]:
        if await session.scalar(select(User.id).where(condition).limit(1)) is not None:
            await session.commit()
            raise HTTPException(409, detail)
    encoded = await asyncio.to_thread(hash_club_password, payload.password)
    user = User(
        account_type=AccountType.player, login=payload.login, password_hash=encoded,
        phone=payload.phone, email=payload.email, name=payload.name,
        last_name=payload.last_name, middle_name=payload.middle_name, city_id="moscow",
        terms_version=settings.terms_version, terms_accepted_at=now,
        consent_version=settings.consent_version, consent_accepted_at=now,
    )
    session.add(user)
    try:
        await session.flush()
        return await issue_tokens(session, user)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "account already registered") from exc


@router.post("/login", response_model=TokenPair)
async def login(
    payload: ClubLoginIn, request: Request, session: AsyncSession = Depends(get_session),
) -> TokenPair:
    try:
        if payload.login == "moderator":
            return await moderator_auth.login_moderator(payload, request, session)
        if payload.login == "admin":
            # Keep developer access restricted to the existing local/dev environments.
            if not auth.settings.allow_dev_auth:
                raise HTTPException(401, "invalid login or password")
            client_ip, now = await club_auth.check_login_limits(payload, request, session)
            verified = await asyncio.to_thread(
                verify_club_password, payload.password, _DEVELOPER_PASSWORD_HASH,
            )
            if not verified:
                session.add(ClubLoginAttempt(login=payload.login, client_ip=client_ip, created_at=now))
                await session.commit()
                raise HTTPException(401, "invalid login or password")
            return await auth.developer_login(session)
        user = await session.scalar(select(User).where(
            User.login == payload.login, User.account_type == AccountType.player,
        ))
        if user is not None:
            client_ip, now = await club_auth.check_login_limits(payload, request, session)
            verified = await asyncio.to_thread(
                verify_club_password, payload.password, user.password_hash or _DEVELOPER_PASSWORD_HASH,
            )
            if not verified or not user.password_hash or user.deleted_at is not None:
                session.add(ClubLoginAttempt(login=payload.login, client_ip=client_ip, created_at=now))
                await session.commit()
                raise HTTPException(401, "invalid login or password")
            return await issue_tokens(session, user)
        return await club_auth.login_club(payload, request, session)
    except HTTPException as exc:
        if exc.status_code == 401:
            raise HTTPException(401, "invalid login or password") from exc
        raise
