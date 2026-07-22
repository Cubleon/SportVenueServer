from app.core.config import settings
from app.db.session import AsyncSessionLocal, Base, engine
from app.services.seed import seed_database


async def init_database() -> None:
    if settings.auto_create_tables:
        import app.models  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    if settings.auto_seed:
        async with AsyncSessionLocal() as session:
            await seed_database(session)

