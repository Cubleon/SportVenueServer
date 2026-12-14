"""Issue a club login: python -m app.cli.issue_club --login example-club."""
import argparse
import asyncio
from getpass import getpass
import sys
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_club_password, normalize_club_login
from app.db.session import AsyncSessionLocal
from app.domain.enums import AccountType
from app.models import User


async def issue_club_account(
    session: AsyncSession, login: str, password: str, *, user_id: UUID | None = None,
) -> User:
    login = normalize_club_login(login)
    password_hash = await asyncio.to_thread(hash_club_password, password)
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"club-login:{login}"})
    if await session.scalar(select(User.id).where(User.club_login == login)) is not None:
        raise ValueError("this club login has already been issued")
    if user_id:
        user = await session.get(User, user_id)
        if user is None or user.account_type != AccountType.club:
            raise ValueError("the existing account must be a club account")
        if user.club_login or user.club_password_hash:
            raise ValueError("the existing account already has issued credentials")
    else:
        user = User(account_type=AccountType.club, city_id="moscow")
        session.add(user)
    user.club_login = login
    user.club_password_hash = password_hash
    await session.commit()
    return user


async def _run(args, password: str) -> None:
    async with AsyncSessionLocal() as session:
        user = await issue_club_account(session, args.login, password, user_id=args.user_id)
        print(f"Issued club login {user.club_login} (account {user.id}).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Issue a club account; password is never a command-line argument.")
    parser.add_argument("--login", required=True)
    parser.add_argument("--user-id", type=UUID, help="Attach credentials to an existing club account, preserving its data.")
    parser.add_argument("--password-stdin", action="store_true", help="Read one password line from stdin for automation.")
    args = parser.parse_args()
    password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass("Club password: ")
    if not args.password_stdin and password != getpass("Repeat club password: "):
        parser.error("passwords do not match")
    try:
        asyncio.run(_run(args, password))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
