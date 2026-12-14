"""Local test credentials; production accounts are issued through the CLI."""
import asyncio
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_club_password
from app.domain.enums import AccountType
from app.models import User

LOCAL_TEST_CLUB_USER_ID = UUID("d9f274b4-5c18-48c4-8997-720080efb9b0")


async def seed_local_test_club(session: AsyncSession) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('club-login:club'))"))
    if await session.scalar(select(User.id).where(User.club_login == "club")) is not None:
        return
    user = await session.get(User, LOCAL_TEST_CLUB_USER_ID)
    if user is not None:
        # Preserve an already-issued identity, password, and profile.
        if user.account_type != AccountType.club or user.club_login or user.club_password_hash:
            return
    else:
        user = User(id=LOCAL_TEST_CLUB_USER_ID, account_type=AccountType.club, city_id="moscow")
        session.add(user)
    user.club_login = "club"
    user.club_password_hash = await asyncio.to_thread(hash_club_password, "password")
    await session.commit()
