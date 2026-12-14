"""All public authentication methods resolve an explicitly registered player."""
from fastapi import HTTPException
from sqlalchemy import select

from app.domain.enums import AccountType
from app.models import User


async def registered_player(session, contact_field, value):
    user = await session.scalar(select(User).where(
        contact_field == value,
        User.account_type == AccountType.player,
        User.login.is_not(None), User.password_hash.is_not(None),
        User.deleted_at.is_(None),
    ))
    if user is None:
        raise HTTPException(404, "registration required")
    return user
