from dataclasses import replace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from starlette.requests import Request
from sqlalchemy import func, select

from app.api import auth, club_auth, moderator_auth, password_auth
from app.core.security import utcnow
from app.models import RefreshToken
from app.schemas import ClubLoginIn
from app.services.club_accounts import seed_local_test_club
from app.services.moderator_accounts import seed_local_test_moderator
from test_club_accounts import ClubAccountFixture


class PasswordLoginGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_developer_password_login_is_disabled_without_database_access(self):
        request = Request({"type": "http", "client": ("127.0.0.1", 1234)})
        for environment, enabled in [
            ("production", True), ("staging", True), ("unknown", True), ("local", False),
        ]:
            with self.subTest(environment=environment, enabled=enabled):
                session = AsyncMock()
                with patch.object(auth, "settings", replace(
                    auth.settings, environment=environment, dev_auth_enabled=enabled,
                )):
                    with self.assertRaises(HTTPException) as raised:
                        await password_auth.login(
                            ClubLoginIn(login="admin", password="password"), request, session,
                        )
                self.assertEqual(raised.exception.status_code, 401)
                session.execute.assert_not_called()
                session.commit.assert_not_called()

    async def test_wrong_developer_password_never_calls_developer_endpoint(self):
        request = Request({"type": "http", "client": ("127.0.0.1", 1234)})
        session = AsyncMock()
        session.add = Mock()
        with patch.object(auth, "settings", replace(
            auth.settings, environment="local", dev_auth_enabled=True,
        )), patch.object(club_auth, "check_login_limits", new=AsyncMock(
            return_value=("127.0.0.1", utcnow()),
        )), patch.object(auth, "developer_login", new=AsyncMock()) as developer:
            with self.assertRaises(HTTPException) as raised:
                await password_auth.login(
                    ClubLoginIn(login="admin", password="wrong"), request, session,
                )
        self.assertEqual(raised.exception.status_code, 401)
        developer.assert_not_awaited()
        session.commit.assert_awaited_once()


class PasswordLoginTests(ClubAccountFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.client._transport.app.include_router(password_auth.router, prefix="/api/v1")
        self.settings_patch = patch.object(auth, "settings", replace(
            auth.settings, environment="local", dev_auth_enabled=True,
        ))
        self.settings_patch.start()
        async with self.sessions() as session:
            await seed_local_test_club(session)
            await seed_local_test_moderator(session)

    async def asyncTearDown(self):
        self.settings_patch.stop()
        await super().asyncTearDown()

    async def login(self, login, password="password"):
        return await self.client.post("auth/login", json={"login": login, "password": password})

    async def test_shared_form_returns_each_role_and_refreshable_sessions(self):
        for login, role in [("admin", "player"), ("moderator", "moderator"), ("club", "club")]:
            with self.subTest(login=login):
                response = await self.login(f"  {login.upper()}  ")
                self.assertEqual(response.status_code, 200, response.text)
                tokens = response.json()
                profile = await self.client.get("me", headers={
                    "Authorization": "Bearer " + tokens["access_token"],
                })
                self.assertEqual(profile.status_code, 200, profile.text)
                self.assertEqual(profile.json()["account_type"], role)
                if login == "admin":
                    self.assertEqual(profile.json()["id"], str(auth.DEV_USER_ID))
                refresh = await self.client.post("auth/refresh", json={
                    "refresh_token": tokens["refresh_token"],
                })
                self.assertEqual(refresh.status_code, 200, refresh.text)

    async def test_incorrect_credentials_have_one_error_and_issue_no_tokens(self):
        errors = []
        for login in ["admin", "moderator", "club", "missing"]:
            response = await self.login(login, "wrong")
            self.assertEqual(response.status_code, 401, response.text)
            errors.append(response.json())
        self.assertTrue(all(error == errors[0] for error in errors))
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 0)

    async def test_developer_password_attempts_are_throttled(self):
        for _ in range(5):
            self.assertEqual((await self.login("admin", "wrong")).status_code, 401)
        throttled = await self.login("admin")
        self.assertEqual(throttled.status_code, 429)
        self.assertEqual(throttled.headers["Retry-After"], "60")

    async def test_moderator_limits_are_shared_with_legacy_endpoint(self):
        for _ in range(5):
            self.assertEqual((await self.login("moderator", "wrong")).status_code, 401)
        request = Request({"type": "http", "client": ("127.0.0.1", 1234)})
        async with self.sessions() as session:
            with self.assertRaises(HTTPException) as raised:
                await moderator_auth.login_moderator(
                    ClubLoginIn(login="moderator", password="password"), request, session,
                )
        self.assertEqual(raised.exception.status_code, 429)
