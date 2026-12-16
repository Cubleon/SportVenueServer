import asyncio
from dataclasses import replace
import os
import unittest
from unittest.mock import AsyncMock, patch
import uuid

from fastapi import FastAPI, HTTPException
import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth, users
from app import main
from app.core.config import DEFAULT_JWT_SECRET, EXAMPLE_JWT_SECRET
from app.core.security import decode_token
from app.db.session import Base, get_session
from app.models import RefreshToken, User


class DeveloperLoginGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_startup_rejects_placeholders_and_wildcard_before_initializing_database(self):
        config = replace(main.settings, environment=" PROD ", jwt_secret="a-custom-secret-for-tests",
                         cors_origins="https://app.example.test", payment_worker_enabled=False)
        for overrides, message in [
            ({"jwt_secret": DEFAULT_JWT_SECRET}, "JWT_SECRET"),
            ({"jwt_secret": EXAMPLE_JWT_SECRET}, "JWT_SECRET"),
            ({"jwt_secret": " "}, "JWT_SECRET"),
            ({"cors_origins": "*"}, "CORS_ORIGINS"),
            ({"cors_origins": "https://app.example.test, *"}, "CORS_ORIGINS"),
        ]:
            with self.subTest(overrides=overrides), patch.object(main, "settings", replace(config, **overrides)), \
                    patch.object(main, "init_database", new_callable=AsyncMock) as init:
                with self.assertRaisesRegex(RuntimeError, message):
                    async with main.lifespan(main.app):
                        self.fail("production application started with unsafe configuration")
                init.assert_not_awaited()

        with patch.object(main, "settings", config), patch.object(main, "init_database", new_callable=AsyncMock) as init:
            async with main.lifespan(main.app):
                init.assert_awaited_once()

    async def test_disabled_outside_development_without_database_access(self):
        for environment, enabled in [
            ("production", True), ("PROD", True), ("staging", True),
            ("unknown", True), ("local", False), ("development", False),
        ]:
            with self.subTest(environment=environment, enabled=enabled):
                session = AsyncMock()
                with patch.object(auth, "settings", replace(
                    auth.settings, environment=environment, dev_auth_enabled=enabled,
                )):
                    with self.assertRaises(HTTPException) as raised:
                        await auth.developer_login(session)
                self.assertEqual(raised.exception.status_code, 404)
                session.execute.assert_not_called()
                session.commit.assert_not_called()


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL to an isolated Postgres database")
class DeveloperLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "dev_auth_test_" + uuid.uuid4().hex
        self.engine = create_async_engine(
            os.environ["TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        async with self.engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app = FastAPI()
        app.include_router(auth.router, prefix="/api/v1")
        app.include_router(users.router, prefix="/api/v1")
        app.dependency_overrides[get_session] = session_dependency
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.settings_patch = patch.object(auth, "settings", replace(
            auth.settings, environment="local", dev_auth_enabled=True,
        ))
        self.settings_patch.start()

    async def asyncTearDown(self):
        self.settings_patch.stop()
        await self.client.aclose()
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def test_login_profile_refresh_and_account_reuse(self):
        first = await self.client.post("/api/v1/auth/dev")
        self.assertEqual(first.status_code, 200)
        tokens = first.json()
        self.assertEqual(decode_token(tokens["access_token"], "access")["sub"], str(auth.DEV_USER_ID))
        headers = {"Authorization": "Bearer " + tokens["access_token"]}
        profile = await self.client.get("/api/v1/me", headers=headers)
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json()["name"], "Разработчик")
        await self.client.patch("/api/v1/me", headers=headers, json={"name": "Тестировщик"})
        second = await self.client.post("/api/v1/auth/dev", json={"phone": "+79000000001"})
        self.assertEqual(second.status_code, 200)
        profile = await self.client.get("/api/v1/me", headers=headers)
        self.assertEqual(profile.json()["name"], "Тестировщик")
        self.assertIsNone(profile.json()["phone"])
        refreshed = await self.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(tokens["refresh_token"], refreshed.json()["refresh_token"])
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 1)

    async def test_concurrent_first_login_creates_one_account(self):
        responses = await asyncio.gather(*[
            self.client.post("/api/v1/auth/dev") for _ in range(4)
        ])
        self.assertTrue(all(response.status_code == 200 for response in responses))
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 4)
