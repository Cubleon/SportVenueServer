from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
from uuid import uuid4

from jose import JWTError, jwt

from app.core.config import settings


class TokenError(ValueError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone)
    if len(digits) == 10:
        digits = f"7{digits}"
    if len(digits) == 11 and digits.startswith("8"):
        digits = f"7{digits[1:]}"
    if len(digits) != 11 or not digits.startswith("7"):
        raise ValueError("phone must be a valid Russian +7 number")
    return f"+{digits}"


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not re.fullmatch(
        r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}", email
    ):
        raise ValueError("email must be a valid address")
    local, domain = email.rsplit("@", 1)
    if len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in email:
        raise ValueError("email must be a valid address")
    if any(not label or label.startswith("-") or label.endswith("-") or len(label) > 63
           for label in domain.split(".")):
        raise ValueError("email must be a valid address")
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.split("+", 1)[0].replace(".", "")
        if not re.fullmatch(r"[a-z0-9]+", local):
            raise ValueError("email must be a valid Gmail address")
        domain = "gmail.com"
    return f"{local}@{domain}"


def hash_secret(value: str) -> str:
    return hmac.new(
        settings.jwt_secret.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_access_token(user_id: str) -> tuple[str, datetime]:
    expires_at = utcnow() + timedelta(minutes=settings.access_token_minutes)
    payload = {
        "sub": user_id,
        "type": "access",
        "exp": expires_at,
        "iat": utcnow(),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm), expires_at


def create_refresh_token(user_id: str) -> tuple[str, str, datetime]:
    expires_at = utcnow() + timedelta(days=settings.refresh_token_days)
    payload = {
        "sub": user_id,
        "type": "refresh",
        "jti": str(uuid4()),
        "exp": expires_at,
        "iat": utcnow(),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, hash_secret(token), expires_at


def decode_token(token: str, expected_type: str) -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError as exc:
        raise TokenError("invalid token") from exc
    if payload.get("type") != expected_type:
        raise TokenError("invalid token type")
    if not payload.get("sub"):
        raise TokenError("missing token subject")
    return payload
