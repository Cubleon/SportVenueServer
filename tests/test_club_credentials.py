from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select, text, update

from app.api import club_auth
from app.cli.issue_club import issue_club_account
from app.core.config import Settings
from app.core.security import hash_club_password, verify_club_password, utcnow
from app.db import init_db
from app.domain.enums import AccountType
from app.models import ClubLoginAttempt, RefreshToken, User
from app.services.club_accounts import LOCAL_TEST_CLUB_USER_ID, seed_local_test_club
from test_club_accounts import ClubAccountFixture


class ClubPasswordHashTests(unittest.TestCase):
    def test_salted_hashes_verify_without_storing_plaintext(self):
        first = hash_club_password("password")
        second = hash_club_password("password")
        self.assertNotEqual(first, second)
        self.assertNotIn("password", first)
        self.assertTrue(verify_club_password("password", first))
        self.assertFalse(verify_club_password("wrong-password", first))
        for malformed in [None, "", "password", "pbkdf2_sha256$2$bad$bad"]:
            self.assertFalse(verify_club_password("password", malformed))

    def test_local_seed_is_never_enabled_outside_known_development_environments(self):
        for environment in ["production", "PROD", "staging", "unknown"]:
            self.assertFalse(replace(Settings(), environment=environment, local_test_club_enabled=True).allow_local_test_club)
        self.assertTrue(replace(Settings(), environment="local", local_test_club_enabled=True).allow_local_test_club)
        self.assertFalse(replace(Settings(), environment="local", local_test_club_enabled=False).allow_local_test_club)


class ClubCredentialTests(ClubAccountFixture):

    async def login(self, login="issued-club", password="password"):
        return await self.client.post("auth/club/login", json={"login": login, "password": password})

    async def issue(self):
        async with self.sessions() as session:
            user = await issue_club_account(session, "issued-club", "password")
            return user.id

    async def test_issued_password_signin_profile_setup_refresh_and_no_public_creation(self):
        user_id = await self.issue()
        response = await self.login(login="  ISSUED-CLUB ")
        self.assertEqual(response.status_code, 200, response.text)
        headers = {"Authorization": "Bearer " + response.json()["access_token"]}
        profile = (await self.client.get("me", headers=headers)).json()
        self.assertEqual(profile["account_type"], "club")
        self.assertEqual(profile["id"], str(user_id))
        self.assertIsNone(profile["club_name"])
        self.assertNotIn("club_password_hash", profile)
        for invalid in ["  ", "Я", " Я ", "Я" * 161, None]:
            self.assertEqual((await self.client.patch("club/account", headers=headers, json={"club_name": invalid})).status_code, 422)
        saved = await self.client.patch("club/account", headers=headers, json={"club_name": "  Спорт  Клуб  "})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["club_name"], "Спорт Клуб")
        self.assertIsNone(saved.json()["name"])
        self.assertIsNone(saved.json()["last_name"])
        again = await self.login()
        profile = await self.client.get("me", headers={"Authorization": "Bearer " + again.json()["access_token"]})
        self.assertEqual(profile.json()["club_name"], "Спорт Клуб")
        refresh = await self.client.post("auth/refresh", json={"refresh_token": response.json()["refresh_token"]})
        self.assertEqual(refresh.status_code, 200)
        self.assertEqual((await self.client.post("auth/club/register", json={"login": "new", "password": "password"})).status_code, 404)
        self.assertEqual((await self.client.patch("club/account", headers=self.headers["player"], json={"club_name": "Club"})).status_code, 403)
        self.assertEqual((await self.client.patch("club/account", json={"club_name": "Club"})).status_code, 401)

    async def test_unknown_and_wrong_passwords_have_identical_errors_and_run_verification(self):
        await self.issue()
        original = club_auth.verify_club_password
        with patch.object(club_auth, "verify_club_password", wraps=original) as verify:
            known = await self.login(password="incorrect")
            unknown = await self.login(login="unknown-club", password="incorrect")
        self.assertEqual(known.status_code, 401)
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(known.json(), unknown.json())
        self.assertEqual(verify.call_count, 2)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 0)
            self.assertEqual(await session.scalar(select(func.count()).select_from(ClubLoginAttempt)), 2)

    async def test_login_failure_rate_limits_apply_to_known_unknown_and_shared_ip(self):
        await self.issue()
        for login in ["issued-club", "unknown-club"]:
            for _ in range(5):
                self.assertEqual((await self.login(login, "incorrect")).status_code, 401)
            blocked = await self.login(login)
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.headers["Retry-After"], "60")
        for index in range(10):
            self.assertEqual((await self.login(f"unknown-{index}", "incorrect")).status_code, 401)
        self.assertEqual((await self.login("another-unknown", "incorrect")).status_code, 429)
        async with self.sessions() as session:
            await session.execute(update(ClubLoginAttempt).values(created_at=utcnow() - timedelta(minutes=2)))
            await session.commit()
        self.assertEqual((await self.login()).status_code, 200)

    async def test_local_test_seed_is_idempotent_and_preserves_password_and_name(self):
        async with self.sessions() as session:
            await seed_local_test_club(session)
            first = await session.get(User, LOCAL_TEST_CLUB_USER_ID)
            self.assertIsNone(first.club_name)
            original_hash = first.club_password_hash
            first.club_name = "Наш клуб"
            await session.commit()
            await seed_local_test_club(session)
            await session.refresh(first)
            self.assertEqual(first.club_password_hash, original_hash)
            self.assertEqual(first.club_name, "Наш клуб")
        response = await self.login("club", "password")
        self.assertEqual(response.status_code, 200)
        async with self.sessions() as session:
            account = await session.get(User, LOCAL_TEST_CLUB_USER_ID)
            account.club_password_hash = hash_club_password("changed-password")
            await session.commit()
            await seed_local_test_club(session)
        self.assertEqual((await self.login("club", "password")).status_code, 401)
        self.assertEqual((await self.login("club", "changed-password")).status_code, 200)

    async def test_cli_can_attach_credentials_to_legacy_club_without_resetting_data(self):
        async with self.sessions() as session:
            account = await issue_club_account(session, "legacy-login", "password", user_id=self.ids["owner"])
            self.assertEqual(account.id, self.ids["owner"])
            with self.assertRaises(ValueError):
                await issue_club_account(session, "legacy-login", "another-password")
            with self.assertRaises(ValueError):
                await issue_club_account(session, "player-login", "password", user_id=self.ids["player"])
        self.assertEqual((await self.login("legacy-login", "password")).status_code, 200)

    async def test_local_startup_seeds_requested_default_login(self):
        with patch.object(init_db, "settings", replace(init_db.settings,
                environment="local", local_test_club_enabled=True,
                auto_create_tables=False, auto_seed=True)), patch.object(
                init_db, "AsyncSessionLocal", self.sessions), patch.object(
                init_db, "seed_database", new=AsyncMock()):
            await init_db.init_database()
            await init_db.init_database()
        self.assertEqual((await self.login("club", "password")).status_code, 200)
        async with self.sessions() as session:
            user = await session.get(User, LOCAL_TEST_CLUB_USER_ID)
            self.assertIsNone(user.club_name)
            self.assertIsNone(user.name)
            self.assertIsNone(user.last_name)

    async def test_production_startup_never_seeds_test_credentials(self):
        with patch.object(init_db, "settings", replace(init_db.settings,
                environment="production", local_test_club_enabled=True,
                auto_create_tables=False, auto_seed=True)), patch.object(
                init_db, "AsyncSessionLocal", self.sessions), patch.object(
                init_db, "seed_database", new=AsyncMock()), patch.object(
                init_db, "seed_local_test_club", new=AsyncMock()) as seed:
            await init_db.init_database()
            seed.assert_not_awaited()

    async def test_credential_migration_and_auto_upgrade_are_repeatable_and_preserve_users(self):
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP TABLE club_login_attempts"))
            for field in ["club_login", "club_password_hash", "club_name"]:
                await conn.execute(text(f"ALTER TABLE users DROP COLUMN {field}"))
        sql = Path("migrations/005_club_credentials.sql").read_text()
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        self.assertEqual((await self.login()).status_code, 401)
        async with self.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE users DROP COLUMN club_name"))
        with patch.object(init_db, "engine", self.engine), patch.object(init_db, "settings",
                replace(init_db.settings, auto_create_tables=True, auto_seed=False)):
            await init_db.init_database()
            await init_db.init_database()
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)
            self.assertEqual((await session.get(User, self.ids["owner"])).account_type, AccountType.club)
