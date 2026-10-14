from sqlalchemy import text

from app.core.config import settings
from app.db.session import AsyncSessionLocal, Base, engine
from app.services.seed import seed_database


async def init_database() -> None:
    if settings.auto_create_tables:
        import app.models  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("ALTER TABLE users ALTER COLUMN phone DROP NOT NULL"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(254)"))
            await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)"))
            # Earlier email-login deployments created this table without a
            # delivery marker. create_all cannot add it to an existing table.
            await conn.execute(text(
                "ALTER TABLE email_auth_challenges "
                "ADD COLUMN IF NOT EXISTS provider_email_id VARCHAR(80)"
            ))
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
