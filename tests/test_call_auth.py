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

from app.api import auth
from app.core.security import decode_token, hash_club_password, utcnow
from app.db.session import Base, get_session
from app.db.init_db import upgrade_club_accounts, upgrade_contact_verification
from app.models import City, PhoneCallChallenge, RefreshToken, User
from app.services.sms_ru import CallCheck, CallStatus, SmsRuError


_PLAYER_PASSWORD_HASH = hash_club_password("test-password")


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL to an isolated Postgres database")
class CallAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "call_auth_test_" + uuid.uuid4().hex
        self.engine = create_async_engine(
            os.environ["TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        async with self.engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            # Exercise the explicit upgrade, its repeatability, and create_all
            # against the upgraded schema on every test.
            sql = Path("migrations/001_phone_call_challenges.sql").read_text()
            statements = [s.strip() for s in sql.split(";") if s.strip()]
            for _ in range(2):
                for statement in statements:
                    if statement == "COMMIT" or statement.endswith("BEGIN"):
                        continue
                    await conn.execute(text(statement))
            await conn.run_sync(Base.metadata.create_all)
            await upgrade_club_accounts(conn)
            await upgrade_contact_verification(conn)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(City(id="moscow", name="Москва", timezone="Europe/Moscow", center_lat=55.75, center_lng=37.62))
            session.add(User(phone="+79000000000", email="call@example.test", login="call-player",
                password_hash=_PLAYER_PASSWORD_HASH, name="Иван", last_name="Иванов", city_id="moscow",
                phone_verified_at=utcnow(), email_verified_at=utcnow()))
            await session.commit()

        async def session_dependency():
            async with self.sessions() as session:
                yield session

        app = FastAPI()
        app.include_router(auth.router, prefix="/api/v1")
        app.dependency_overrides[get_session] = session_dependency
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("8.8.8.8", 1234)),
            base_url="http://test",
        )
        self.start_patch = patch.object(auth, "request_call_check", return_value=CallCheck(
            check_id="provider-check-1", call_phone="+78005008275", call_phone_pretty="+7 (800) 500-8275",
        ))
        self.status_patch = patch.object(auth, "get_call_status", return_value=CallStatus.pending)
        # The mocked provider stands for a configured one: starts check the key first.
        self.config_patch = patch.object(auth, "settings", replace(auth.settings, sms_ru_api_id="test-key"))
        self.start_provider = self.start_patch.start()
        self.status_provider = self.status_patch.start()
        self.config_patch.start()

    async def asyncTearDown(self):
        self.config_patch.stop()
        self.start_patch.stop()
        self.status_patch.stop()
        await self.client.aclose()
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def start(self, **overrides):
        return await self.client.post("/api/v1/auth/call/start", json={
            "phone": "8 (900) 000-00-00", "consent_accepted": True, **overrides,
        })

    async def check(self, challenge_id):
        return await self.client.post("/api/v1/auth/call/status", json={"challenge_id": challenge_id})

    async def test_start_binds_provider_id_to_normalized_phone_and_bounds_expiry(self):
        before = utcnow()
        with patch.object(auth, "settings", replace(auth.settings, phone_challenge_minutes=30)):
            response = await self.start()
        self.assertEqual(response.status_code, 201)
        result = response.json()
        self.assertEqual(result["call_phone"], "+78005008275")
        self.assertNotIn("provider_check_id", result)
        self.assertNotIn("code", result)
        self.assertLessEqual(datetime.fromisoformat(result["expires_at"]), utcnow() + timedelta(minutes=5))
        self.assertGreater(datetime.fromisoformat(result["expires_at"]), before + timedelta(minutes=4))
        self.start_provider.assert_awaited_once_with("79000000000", "8.8.8.8")
        async with self.sessions() as session:
            challenge = await session.get(PhoneCallChallenge, uuid.UUID(result["challenge_id"]))
            self.assertEqual(challenge.phone, "+79000000000")
            self.assertEqual(challenge.provider_check_id, "provider-check-1")

    async def test_consent_and_phone_are_validated_before_provider_request(self):
        self.assertEqual((await self.start(consent_accepted=False)).status_code, 400)
        self.assertEqual((await self.start(phone="123")).status_code, 422)
        self.start_provider.assert_not_awaited()

    async def test_pending_never_issues_tokens_and_can_be_polled_more_than_five_times(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        for _ in range(6):
            response = await self.check(challenge_id)
            self.assertEqual(response.json(), {"status": "pending", "tokens": None})
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 0)
        self.status_provider.assert_awaited_with("provider-check-1")

    async def test_confirmation_issues_tokens_once_even_with_concurrent_polls(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        self.status_provider.return_value = CallStatus.confirmed
        responses = await asyncio.gather(self.check(challenge_id), self.check(challenge_id))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 400])
        result = next(r.json() for r in responses if r.status_code == 200)
        self.assertEqual(result["status"], "confirmed")
        claims = decode_token(result["tokens"]["access_token"], "access")
        async with self.sessions() as session:
            user = await session.get(User, uuid.UUID(claims["sub"]))
            self.assertEqual(user.phone, "+79000000000")
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 1)
        self.status_provider.assert_awaited_once()
        refresh = await self.client.post("/api/v1/auth/refresh", json={
            "refresh_token": result["tokens"]["refresh_token"],
        })
        self.assertEqual(refresh.status_code, 200)

    async def test_existing_account_is_reused(self):
        async with self.sessions() as session:
            user = await session.scalar(select(User).where(User.phone == "+79000000000"))
            user.name = "Existing"
            await session.commit()
            user_id = str(user.id)
        challenge_id = (await self.start()).json()["challenge_id"]
        self.status_provider.return_value = CallStatus.confirmed
        result = (await self.check(challenge_id)).json()
        self.assertEqual(decode_token(result["tokens"]["access_token"], "access")["sub"], user_id)

    async def test_local_expiry_does_not_contact_provider(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        async with self.sessions() as session:
            await session.execute(update(PhoneCallChallenge).values(expires_at=utcnow() - timedelta(seconds=1)))
            await session.commit()
        self.assertEqual((await self.check(challenge_id)).json(), {"status": "expired", "tokens": None})
        self.status_provider.assert_not_awaited()
        self.assertEqual((await self.check(challenge_id)).status_code, 400)

    async def test_provider_expiry_consumes_challenge(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        self.status_provider.return_value = CallStatus.expired
        self.assertEqual((await self.check(challenge_id)).json(), {"status": "expired", "tokens": None})
        self.assertEqual((await self.check(challenge_id)).status_code, 400)

    async def test_expiry_during_provider_request_cannot_issue_tokens(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        self.status_provider.return_value = CallStatus.confirmed
        with patch.object(auth, "utcnow", side_effect=[utcnow(), utcnow() + timedelta(minutes=6)]):
            self.assertEqual((await self.check(challenge_id)).json()["status"], "expired")

    async def test_status_provider_failure_can_be_retried(self):
        challenge_id = (await self.start()).json()["challenge_id"]
        self.status_provider.side_effect = SmsRuError("SMS.RU is temporarily unavailable")
        self.assertEqual((await self.check(challenge_id)).status_code, 502)
        self.status_provider.side_effect = None
        self.status_provider.return_value = CallStatus.confirmed
        self.assertEqual((await self.check(challenge_id)).json()["status"], "confirmed")

    async def test_failed_start_does_not_save_challenge(self):
        self.start_provider.side_effect = SmsRuError("SMS.RU is temporarily unavailable")
        self.assertEqual((await self.start()).status_code, 502)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(PhoneCallChallenge)), 0)

    async def test_unknown_and_legacy_challenges_cannot_authenticate(self):
        self.assertEqual((await self.check(str(uuid.uuid4()))).status_code, 400)
        self.assertEqual((await self.check("not-a-uuid")).status_code, 422)
        self.assertEqual((await self.client.post("/api/v1/auth/call/verify", json={
            "challenge_id": str(uuid.uuid4()), "code": "1111",
        })).status_code, 404)
        self.status_provider.assert_not_awaited()

    async def test_concurrent_starts_are_limited_and_restart_invalidates_previous_check(self):
        first, second = await asyncio.gather(self.start(), self.start())
        self.assertEqual(sorted([first.status_code, second.status_code]), [201, 429])
        old = (first if first.status_code == 201 else second).json()["challenge_id"]
        self.start_provider.assert_awaited_once()
        async with self.sessions() as session:
            await session.execute(update(PhoneCallChallenge).values(created_at=utcnow() - timedelta(minutes=2)))
            await session.commit()
        self.assertEqual((await self.start()).status_code, 201)
        self.assertEqual((await self.check(old)).status_code, 400)
