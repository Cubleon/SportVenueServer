"""Persistent moderator test account, seeded only in local development."""
import asyncio
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_club_password
from app.domain.enums import AccountType
from app.models import User

LOCAL_TEST_MODERATOR_USER_ID = UUID("91c95cd4-5d50-43a9-96dd-2026466b6fab")


async def seed_local_test_moderator(session: AsyncSession) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('moderator-login:moderator'))"))
    if await session.scalar(select(User.id).where(User.moderator_login == "moderator")) is not None:
        return
    user = await session.get(User, LOCAL_TEST_MODERATOR_USER_ID)
    if user is not None:
        # Preserve an already-issued identity, password, and profile.
        if user.account_type != AccountType.moderator or user.moderator_login or user.moderator_password_hash:
            return
    else:
        user = User(id=LOCAL_TEST_MODERATOR_USER_ID, account_type=AccountType.moderator, city_id="moscow")
        session.add(user)
    user.moderator_login = "moderator"
    user.moderator_password_hash = await asyncio.to_thread(hash_club_password, "password")
    await session.commit()
