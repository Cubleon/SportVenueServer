"""Grant/revoke payment access on an existing account. No public role updates."""
import argparse
import asyncio
from uuid import UUID

from app.db.session import AsyncSessionLocal, engine
from app.models import User


async def set_payment_admin(user_id, *, revoke=False):
    async with AsyncSessionLocal() as session:
        user = await session.get(User, user_id, with_for_update=True)
        if user is None or user.deleted_at is not None:
            raise ValueError("Аккаунт не найден или удалён")
        user.is_payment_admin = not revoke
        await session.commit()


async def run(args):
    try:
        await set_payment_admin(args.user_id, revoke=args.revoke)
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Выдать или отозвать доступ администратора оплат")
    parser.add_argument("--user-id", type=UUID, required=True)
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print("Доступ администратора оплат отозван" if args.revoke else "Доступ администратора оплат выдан")


if __name__ == "__main__":
    main()
