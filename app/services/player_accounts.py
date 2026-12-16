"""All public authentication methods resolve an explicitly registered player."""
from fastapi import HTTPException
from sqlalchemy import select, update

from app.domain.enums import AccountType
from app.models import User


def _verified_field(contact_field):
    return User.phone_verified_at if contact_field is User.phone else User.email_verified_at


async def registered_player(session, contact_field, value, *, owner_id=None):
    """Return the player who may sign in with this phone or email.

    Registration stores contacts without proof of ownership, so a code or a
    call only signs in to an account whose contact was verified. Until then
    only the account's own owner (``owner_id``, from a signed-in request or a
    challenge it started) may use the contact, which is how it gets verified.
    """
    user = await session.scalar(select(User).where(
        contact_field == value,
        User.account_type == AccountType.player,
        User.login.is_not(None), User.password_hash.is_not(None),
        User.deleted_at.is_(None),
    ))
    if user is None:
        raise HTTPException(404, "registration required")
    verified = getattr(user, _verified_field(contact_field).key)
    if verified is None and user.id != owner_id:
        raise HTTPException(403, "contact is not verified; sign in with password and confirm it")
    return user


def mark_verified(user, contact_field, now) -> None:
    field = _verified_field(contact_field).key
    if getattr(user, field) is None:
        setattr(user, field, now)


async def release_unverified_contact(session, contact_field, value) -> None:
    """Free a contact that another player registered but never verified."""
    await session.execute(update(User).where(
        contact_field == value,
        User.account_type == AccountType.player,
        _verified_field(contact_field).is_(None),
    ).values({contact_field.key: None}))


async def verified_contact_taken(session, contact_field, value) -> bool:
    return await session.scalar(select(User.id).where(
        contact_field == value,
        User.account_type == AccountType.player,
        _verified_field(contact_field).is_not(None),
    ).limit(1)) is not None
