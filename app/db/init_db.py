from sqlalchemy import text

from app.core.config import settings
from app.db.session import AsyncSessionLocal, Base, engine
from app.services.seed import seed_database


async def init_database() -> None:
    if settings.auto_create_tables:
        import app.models  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # `create_all` does not add columns to an existing local MVP
            # database. Keep pre-integration volumes compatible until proper
            # Alembic migrations replace AUTO_CREATE_TABLES.
            await conn.execute(
                text(
                    "ALTER TABLE bookings "
                    "ADD COLUMN IF NOT EXISTS payment_mode VARCHAR(5) "
                    "NOT NULL DEFAULT 'split'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE bookings "
                    "ALTER COLUMN payment_mode SET DEFAULT 'split'"
                )
            )

    if settings.auto_seed:
        async with AsyncSessionLocal() as session:
            await seed_database(session)
