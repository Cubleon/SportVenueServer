from dataclasses import replace
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from fastapi import FastAPI
import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import users
from app.core.security import create_access_token
from app.db import init_db
from app.db.session import Base, get_session
from app.models import Sport, User


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL to an isolated Postgres database")
class ProfileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "profile_test_" + uuid.uuid4().hex
        self.engine = create_async_engine(
            os.environ["TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        async with self.engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            sport = Sport(id="football", name="Футбол", icon="⚽", color="#00C853", sort_order=10)
            self.user_id = uuid.uuid4()
            self.other_user_id = uuid.uuid4()
            session.add_all([
                User(id=self.user_id, email="profile@example.test", name="Леонид",
                     last_name="Кубинский", preferred_sports=[sport]),
                User(id=self.other_user_id, phone="+79000000001", name="Другой"),
            ])
            await session.commit()

        # Exercise the explicit migration against an existing user table.
        async with self.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE users DROP COLUMN middle_name"))
            for _ in range(2):
                for statement in Path("migrations/003_profile_middle_name.sql").read_text().split(";"):
                    statement = statement.strip()
                    if statement and statement != "COMMIT" and not statement.endswith("BEGIN"):
                        await conn.execute(text(statement))

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app = FastAPI()
        app.include_router(users.router, prefix="/api/v1")
        app.dependency_overrides[get_session] = session_dependency
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        token, _ = create_access_token(str(self.user_id))
        self.headers = {"Authorization": f"Bearer {token}"}

    async def asyncTearDown(self):
        await self.client.aclose()
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def update(self, payload):
        return await self.client.patch("/api/v1/me", json=payload, headers=self.headers)

    async def read(self):
        response = await self.client.get("/api/v1/me", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def test_full_name_is_persisted_without_changing_account_or_preferences(self):
        response = await self.update({
            "name": "  Леонид  ", "last_name": "Кубинский", "middle_name": " Александр  Сергеевич ",
        })
        self.assertEqual(response.status_code, 200)
        saved = response.json()
        self.assertEqual(saved["name"], "Леонид")
        self.assertEqual(saved["last_name"], "Кубинский")
        self.assertEqual(saved["middle_name"], "Александр Сергеевич")
        self.assertEqual(saved["email"], "profile@example.test")
        self.assertIsNone(saved["phone"])
        self.assertEqual([sport["id"] for sport in saved["preferred_sports"]], ["football"])
        self.assertEqual(await self.read(), saved)
        async with self.sessions() as session:
            other = await session.get(User, self.other_user_id)
            self.assertEqual(other.name, "Другой")
            self.assertIsNone(other.last_name)
            self.assertIsNone(other.middle_name)

    async def test_partial_updates_preserve_names_and_allow_removing_patronymic(self):
        self.assertEqual((await self.update({"middle_name": "Александрович"})).status_code, 200)
        self.assertEqual((await self.update({"name": "Алексей"})).status_code, 200)
        saved = await self.read()
        self.assertEqual(saved["name"], "Алексей")
        self.assertEqual(saved["last_name"], "Кубинский")
        self.assertEqual(saved["middle_name"], "Александрович")
        for blank in ["  ", None]:
            await self.update({"middle_name": "Александрович"})
            self.assertEqual((await self.update({"middle_name": blank})).status_code, 200)
            saved = await self.read()
            self.assertIsNone(saved["middle_name"])
            self.assertEqual(saved["name"], "Алексей")
            self.assertEqual(saved["last_name"], "Кубинский")

    async def test_invalid_names_do_not_overwrite_saved_profile(self):
        original = await self.read()
        for field in ["name", "last_name", "middle_name"]:
            for invalid in ["Я" * 81, ["Иван"]]:
                response = await self.update({field: invalid})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(await self.read(), original)

    async def test_profile_requires_authentication(self):
        self.assertEqual((await self.client.get("/api/v1/me")).status_code, 401)
        response = await self.client.patch("/api/v1/me", json={"name": "Чужой"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual((await self.read())["name"], "Леонид")

    async def test_automatic_upgrade_is_repeatable_and_preserves_existing_names(self):
        async with self.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE users DROP COLUMN middle_name"))
        with patch.object(init_db, "engine", self.engine), patch.object(
            init_db, "settings", replace(init_db.settings, auto_create_tables=True, auto_seed=False),
        ):
            await init_db.init_database()
            await init_db.init_database()
        saved = await self.read()
        self.assertEqual(saved["id"], str(self.user_id))
        self.assertEqual(saved["name"], "Леонид")
        self.assertEqual(saved["last_name"], "Кубинский")
        self.assertIsNone(saved["middle_name"])
