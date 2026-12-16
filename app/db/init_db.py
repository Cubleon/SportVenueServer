from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from pathlib import Path

from app.core.config import settings
from app.db.session import AsyncSessionLocal, Base, engine
from app.models import User
from app.services.seed import seed_database
from app.services.club_accounts import LOCAL_TEST_CLUB_USER_ID, seed_local_test_club
from app.services.moderator_accounts import LOCAL_TEST_MODERATOR_USER_ID, seed_local_test_moderator


async def init_database() -> None:
    if settings.auto_create_tables:
        import app.models  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("ALTER TABLE users ALTER COLUMN phone DROP NOT NULL"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(254)"))

            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS middle_name VARCHAR(80)"))
            await upgrade_club_accounts(conn)
            await upgrade_club_credentials(conn)
            await upgrade_club_deletion(conn)
            await upgrade_venue_moderation(conn)
            await upgrade_player_registration(conn)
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
            await upgrade_payments(conn)
            await upgrade_booking_terms(conn)
            await upgrade_contact_verification(conn)

        # Text-based ALTER statements do not invalidate asyncpg prepared
        # statements on other pooled connections. Reconnect after upgrades.
        await engine.dispose()

    if settings.auto_seed:
        async with AsyncSessionLocal() as session:
            await seed_database(session)
            if settings.allow_local_test_club:
                await seed_local_test_club(session)
            if settings.allow_local_test_moderator:
                await seed_local_test_moderator(session)
            await reject_local_test_accounts(session)
    else:
        async with AsyncSession(engine) as session:
            await reject_local_test_accounts(session)


async def reject_local_test_accounts(session) -> None:
    """Seeded local test logins are never removed, and their sign-in has no
    environment check: refuse to serve them outside local development."""
    if settings.environment.strip().lower() in {"local", "development", "dev"}:
        return
    if await session.scalar(text("SELECT to_regclass('users')")) is None:
        return
    found = list(await session.scalars(select(User.id).where(or_(
        and_(User.id == LOCAL_TEST_CLUB_USER_ID, User.club_login == "club"),
        and_(User.id == LOCAL_TEST_MODERATOR_USER_ID, User.moderator_login == "moderator"),
    ))))
    if found:
        raise RuntimeError(
            "The database still holds the local test club or moderator account "
            f"({', '.join(str(user_id) for user_id in found)}), which is only for "
            "ENVIRONMENT=local, development or dev. Remove its issued login before "
            f"starting with ENVIRONMENT={settings.environment.strip() or '(empty)'}."
        )


async def upgrade_club_accounts(conn) -> None:
    """Idempotent development upgrade; production uses migration 004."""
    for table in ["users", "phone_call_challenges", "email_auth_challenges"]:
        await conn.execute(text(
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS account_type "
            "VARCHAR(6) NOT NULL DEFAULT 'player'"
        ))
    await conn.execute(text("""
        DO $$
        DECLARE item RECORD;
        BEGIN
          FOR item IN SELECT conname FROM pg_constraint
          WHERE conrelid = 'users'::regclass AND contype = 'u'
            AND array_length(conkey, 1) = 1
            AND conkey[1] IN (SELECT attnum FROM pg_attribute
              WHERE attrelid = 'users'::regclass AND attname IN ('phone', 'email'))
          LOOP EXECUTE format('ALTER TABLE users DROP CONSTRAINT %I', item.conname); END LOOP;
        END $$
    """))
    for contact in ["phone", "email"]:
        await conn.execute(text(f"DROP INDEX IF EXISTS ix_users_{contact}"))
        await conn.execute(text(f"CREATE INDEX ix_users_{contact} ON users ({contact})"))
        await conn.execute(text(
            f"CREATE UNIQUE INDEX IF NOT EXISTS uq_users_{contact}_account_type "
            f"ON users ({contact}, account_type)"
        ))
    await conn.execute(text(
        "ALTER TABLE clubs ADD COLUMN IF NOT EXISTS owner_user_id UUID "
        "REFERENCES users(id) ON DELETE SET NULL"
    ))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_clubs_owner_user_id ON clubs (owner_user_id)"))
    await conn.execute(text(
        "ALTER TABLE venues ADD COLUMN IF NOT EXISTS managed_schedule BOOLEAN NOT NULL DEFAULT FALSE"
    ))
    await conn.execute(text(
        "ALTER TABLE venues ADD COLUMN IF NOT EXISTS cancellation_policy TEXT NOT NULL DEFAULT ''"
    ))


async def upgrade_club_credentials(conn) -> None:
    for name, column_type in [("club_login", "VARCHAR(64)"),
                              ("club_password_hash", "VARCHAR(256)"),
                              ("club_name", "VARCHAR(160)")]:
        await conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {name} {column_type}"))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_club_login ON users (club_login)"))


async def upgrade_club_deletion(conn) -> None:
    for table in ["clubs", "venues"]:
        await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ"))
        await conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_deleted_at ON {table} (deleted_at)"))


async def upgrade_venue_moderation(conn) -> None:
    # AccountType previously used VARCHAR(6); moderator needs nine characters.
    for table in ["users", "phone_call_challenges", "email_auth_challenges"]:
        length = await conn.scalar(text(
            "SELECT character_maximum_length FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table AND column_name = 'account_type'"
        ), {"table": table})
        if length is not None and length < 9:
            await conn.execute(text(f"ALTER TABLE {table} ALTER COLUMN account_type TYPE VARCHAR(9)"))
    await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS moderator_login VARCHAR(64)"))
    await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS moderator_password_hash VARCHAR(256)"))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_moderator_login ON users (moderator_login)"))


async def upgrade_payments(conn) -> None:
    sql = (Path(__file__).resolve().parents[2] / "migrations/008_payments_pilot.sql").read_text()
    await conn.execute(text(sql))


async def upgrade_player_registration(conn) -> None:
    for name, column_type in [("login", "VARCHAR(64)"), ("password_hash", "VARCHAR(256)")]:
        await conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {name} {column_type}"))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_login ON users (login)"))


async def upgrade_contact_verification(conn) -> None:
    sql = (Path(__file__).resolve().parents[2] / "migrations/011_contact_verification.sql").read_text()
    await conn.execute(text(sql))


async def upgrade_booking_terms(conn) -> None:
    sql = (Path(__file__).resolve().parents[2] / "migrations/010_booking_terms.sql").read_text()
    await conn.execute(text(sql))
