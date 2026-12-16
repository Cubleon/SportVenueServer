import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from fastapi import FastAPI
import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth, email_auth, users
from app.core.security import decode_token, hash_club_password, hash_secret, utcnow
from app.db import init_db
from app.db.session import Base, get_session
from app.models import City, EmailAuthChallenge, RefreshToken, User
from app.services.email import EmailDeliveryError


_PLAYER_PASSWORD_HASH = hash_club_password("test-password")


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL to an isolated Postgres database")
class EmailAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "email_auth_test_" + uuid.uuid4().hex
        self.engine = create_async_engine(os.environ["TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": self.schema}})
        async with self.engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("DROP TABLE email_auth_challenges"))
            await conn.execute(text("ALTER TABLE users DROP COLUMN email"))
            await conn.execute(text("ALTER TABLE users ALTER COLUMN phone SET NOT NULL"))
            sql = Path("migrations/002_email_auth.sql").read_text()
            for _ in range(2):
                for statement in sql.split(";"):
                    statement = statement.strip()
                    if statement and statement != "COMMIT" and not statement.endswith("BEGIN"):
                        await conn.execute(text(statement))
            await init_db.upgrade_club_accounts(conn)
            await init_db.upgrade_contact_verification(conn)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(City(id="moscow", name="Москва", center_lat=55.75, center_lng=37.62))
            session.add(User(phone="+79000000001", email="sportvenue@gmail.com", login="email-player",
                password_hash=_PLAYER_PASSWORD_HASH, name="Анна", last_name="Иванова", city_id="moscow",
                phone_verified_at=utcnow(), email_verified_at=utcnow()))
            await session.commit()

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app = FastAPI()
        for router in [auth.router, email_auth.router, users.router]:
            app.include_router(router, prefix="/api/v1")
        app.dependency_overrides[get_session] = session_dependency
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("8.8.8.8", 1234)), base_url="http://test")
        self.mail_patch = patch.object(email_auth, "send_login_code", return_value="provider-email-id")
        self.mail = self.mail_patch.start()
        self.config_patch = patch.object(email_auth, "settings", replace(
            email_auth.settings, environment="local", login_smtp_host="",
            smtp_username="sender@gmail.com", smtp_password="test-app-password",
        ))
        self.config_patch.start()

    async def asyncTearDown(self):
        self.mail_patch.stop()
        self.config_patch.stop()
        await self.client.aclose()
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def start(self, **overrides):
        return await self.client.post("/api/v1/auth/email/start", json={
            "email": " Sport.Venue+app@GMAIL.com ", "consent_accepted": True, **overrides})

    async def verify(self, challenge_id, code=None):
        return await self.client.post("/api/v1/auth/email/verify", json={
            "challenge_id": challenge_id, "code": code if code is not None else self.mail.call_args.args[1]})

    async def age_starts(self):
        async with self.sessions() as session:
            await session.execute(update(EmailAuthChallenge).values(created_at=utcnow() - timedelta(seconds=61)))
            await session.commit()

    async def test_code_is_sent_but_only_a_bound_hash_is_stored(self):
        with patch.object(email_auth.secrets, "randbelow", return_value=1234):
            response = await self.start()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(set(body), {"challenge_id", "expires_at", "resend_available_at"})
        self.mail.assert_awaited_once_with("sport.venue+app@gmail.com", "001234", 5, uuid.UUID(body["challenge_id"]))
        self.assertLessEqual(datetime.fromisoformat(body["expires_at"]), utcnow() + timedelta(minutes=5))
        async with self.sessions() as session:
            row = await session.get(EmailAuthChallenge, uuid.UUID(body["challenge_id"]))
            self.assertEqual(row.code_hash, hash_secret(f"email:{row.id}:001234"))
            self.assertEqual(row.provider_email_id, "provider-email-id")
            self.assertEqual(row.attempts, 0)
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 1)

    async def test_consent_address_and_configuration_precede_delivery(self):
        self.assertEqual((await self.start(consent_accepted=False)).status_code, 400)
        self.assertEqual((await self.start(email="bad")).status_code, 422)
        with patch.object(email_auth, "settings", replace(email_auth.settings, smtp_password="")):
            self.assertEqual((await self.start()).status_code, 503)
        self.mail.assert_not_awaited()

    async def test_wrong_codes_and_attempt_limit_never_issue_tokens(self):
        challenge = (await self.start()).json()["challenge_id"]
        wrong = "000000" if self.mail.call_args.args[1] != "000000" else "999999"
        for _ in range(4):
            self.assertEqual((await self.verify(challenge, wrong)).status_code, 400)
        self.assertEqual((await self.verify(challenge, wrong)).status_code, 429)
        self.assertEqual((await self.verify(challenge)).status_code, 400)
        async with self.sessions() as session:
            row = await session.get(EmailAuthChallenge, uuid.UUID(challenge))
            self.assertEqual(row.attempts, 5)
            self.assertIsNotNone(row.consumed_at)
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 0)

    async def test_confirmation_is_single_use_concurrent_and_allows_onboarding_and_refresh(self):
        challenge = (await self.start()).json()["challenge_id"]
        responses = await asyncio.gather(self.verify(challenge), self.verify(challenge))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 400])
        tokens = next(r.json() for r in responses if r.status_code == 200)
        claims = decode_token(tokens["access_token"], "access")
        headers = {"Authorization": f'Bearer {tokens["access_token"]}'}
        async with self.sessions() as session:
            user = await session.get(User, uuid.UUID(claims["sub"]))
            self.assertEqual(user.email, "sportvenue@gmail.com")
            self.assertEqual(user.phone, "+79000000001")
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 1)
        me = await self.client.get("/api/v1/me", headers=headers)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["email"], "sportvenue@gmail.com")
        self.assertEqual(me.json()["phone"], "+79000000001")
        preferences = await self.client.patch("/api/v1/me", json={"preferred_sport_ids": []}, headers=headers)
        self.assertEqual(preferences.status_code, 200)
        refresh = await self.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        self.assertEqual(refresh.status_code, 200)

    async def test_existing_mailbox_account_is_reused(self):
        async with self.sessions() as session:
            user = await session.scalar(select(User).where(User.email == "sportvenue@gmail.com"))
            user.name = "Existing"
            await session.commit()
            user_id = str(user.id)
        challenge = (await self.start()).json()["challenge_id"]
        tokens = (await self.verify(challenge)).json()
        self.assertEqual(decode_token(tokens["access_token"], "access")["sub"], user_id)

    async def test_expired_unknown_and_unsent_challenges_cannot_sign_in(self):
        challenge = (await self.start()).json()["challenge_id"]
        async with self.sessions() as session:
            await session.execute(update(EmailAuthChallenge).values(expires_at=utcnow() - timedelta(seconds=1)))
            await session.commit()
        self.assertEqual((await self.verify(challenge)).status_code, 410)
        self.assertEqual((await self.verify(str(uuid.uuid4()))).status_code, 400)

    async def test_concurrent_starts_and_gmail_aliases_share_rate_limits(self):
        results = await asyncio.gather(self.start(), self.start(email="sportvenue@googlemail.com"))
        self.assertEqual(sorted(r.status_code for r in results), [201, 429])
        self.mail.assert_awaited_once()

    async def test_successful_resend_invalidates_the_old_challenge(self):
        old = (await self.start()).json()["challenge_id"]
        old_code = self.mail.call_args.args[1]
        await self.age_starts()
        new = (await self.start()).json()["challenge_id"]
        self.assertEqual((await self.verify(old, old_code)).status_code, 400)
        self.assertEqual((await self.verify(new)).status_code, 200)

    async def test_failed_resend_preserves_old_code_and_counts_against_limits(self):
        old = (await self.start()).json()["challenge_id"]
        code = self.mail.call_args.args[1]
        await self.age_starts()
        self.mail.side_effect = EmailDeliveryError("email delivery failed")
        self.assertEqual((await self.start()).status_code, 503)
        self.assertEqual((await self.start()).status_code, 429)
        self.assertEqual((await self.verify(old, code)).status_code, 200)
        async with self.sessions() as session:
            rows = list(await session.scalars(select(EmailAuthChallenge)))
            self.assertEqual(len(rows), 2)
            failed = next(row for row in rows if row.provider_email_id is None)
            self.assertIsNotNone(failed.consumed_at)
            failed_id = str(failed.id)
        self.assertEqual((await self.verify(failed_id, code)).status_code, 400)

    async def test_ip_rate_limit_covers_different_mailboxes(self):
        async with self.sessions() as session:
            for i, email in enumerate([*[f"user{n}@gmail.com" for n in range(5)], "another@gmail.com"]):
                session.add(User(login=f"mail-user-{i}", password_hash=_PLAYER_PASSWORD_HASH,
                    phone=f"+7910000000{i}", email=email, name="Игрок", last_name="Тестовый",
                phone_verified_at=utcnow(), email_verified_at=utcnow()))
            await session.commit()
        for i in range(5):
            self.assertEqual((await self.start(email=f"user{i}@gmail.com")).status_code, 201)
        self.assertEqual((await self.start(email="another@gmail.com")).status_code, 429)

    async def test_automatic_upgrade_preserves_existing_phone_accounts(self):
        async with self.sessions() as session:
            user = User(phone="+79000000000", name="Existing", city_id="moscow")
            session.add(user)
            await session.commit()
            user_id = user.id
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP TABLE email_auth_challenges"))
            await conn.execute(text("ALTER TABLE users DROP COLUMN email"))
            await conn.execute(text("ALTER TABLE users ALTER COLUMN phone SET NOT NULL"))
        with patch.object(init_db, "engine", self.engine), patch.object(init_db, "settings",
            replace(init_db.settings, auto_create_tables=True, auto_seed=False)):
            await init_db.init_database()
            await init_db.init_database()
        async with self.sessions() as session:
            user = await session.get(User, user_id)
            self.assertEqual(user.phone, "+79000000000")
            self.assertIsNone(user.email)
            session.add(User(email="new@gmail.com", city_id="moscow"))
            await session.commit()

    async def _check_upgrade_from_old_email_table(self, *, automatic):
        old_id = (await self.start()).json()["challenge_id"]
        async with self.sessions() as session:
            old = await session.get(EmailAuthChallenge, uuid.UUID(old_id))
            old_hash = old.code_hash
            old_expiry = old.expires_at
        async with self.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE email_auth_challenges DROP COLUMN provider_email_id"))
        if automatic:
            with patch.object(init_db, "engine", self.engine), patch.object(init_db, "settings",
                replace(init_db.settings, auto_create_tables=True, auto_seed=False)):
                await init_db.init_database()
                await init_db.init_database()
        else:
            sql = Path("migrations/002_email_auth.sql").read_text()
            async with self.engine.begin() as conn:
                for _ in range(2):
                    for statement in sql.split(";"):
                        statement = statement.strip()
                        if statement and statement != "COMMIT" and not statement.endswith("BEGIN"):
                            await conn.execute(text(statement))
        async with self.sessions() as session:
            old = await session.get(EmailAuthChallenge, uuid.UUID(old_id))
            self.assertEqual(old.code_hash, old_hash)
            self.assertEqual(old.expires_at, old_expiry)
            self.assertIsNone(old.provider_email_id)
        # New requests must work after upgrading the existing table.
        await self.age_starts()
        started = await self.start()
        self.assertEqual(started.status_code, 201)
        self.assertEqual((await self.verify(started.json()["challenge_id"])).status_code, 200)

    async def test_automatic_upgrade_adds_marker_to_existing_email_table(self):
        await self._check_upgrade_from_old_email_table(automatic=True)

    async def test_explicit_upgrade_adds_marker_to_existing_email_table(self):
        await self._check_upgrade_from_old_email_table(automatic=False)
