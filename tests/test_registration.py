import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select, text

from app.api import auth, email_auth, password_auth
from app.core.security import decode_token, hash_secret, utcnow, verify_club_password
from datetime import timedelta
import uuid
from app.db import init_db
from app.models import Club, EmailAuthChallenge, PhoneCallChallenge, RefreshToken, User, Venue
from app.services import seed
from app.services.sms_ru import CallCheck, CallStatus
from test_club_accounts import ClubAccountFixture


class RegistrationTests(ClubAccountFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.client._transport.app.include_router(password_auth.router, prefix="/api/v1")
        self.patches = [
            patch.object(auth, "request_call_check", return_value=CallCheck(
                check_id="test-call", call_phone="+78005008275", call_phone_pretty="+7 (800) 500-82-75")),
            patch.object(auth, "get_call_status", return_value=CallStatus.confirmed),
            patch.object(email_auth, "send_login_code", return_value="test-email"),
            patch.object(email_auth, "settings", replace(
                email_auth.settings, environment="local", login_smtp_host="",
                smtp_username="sender@example.test", smtp_password="test-password")),
            # The mocked provider stands for a configured one: starts check the key first.
            patch.object(auth, "settings", replace(auth.settings, sms_ru_api_id="test-key")),
        ]
        self.call, self.call_status, self.mail, _, _ = [item.start() for item in self.patches]
        self.payload = dict(login=" New.Player ", password="new-password", phone="8 (999) 123-45-67",
            email="Player.Name+sport@gmail.com", name="  Анна  ", last_name="  Иванова  ",
            middle_name=" Сергеевна ", consent_accepted=True, terms_accepted=True)

    async def asyncTearDown(self):
        for item in reversed(self.patches):
            item.stop()
        await super().asyncTearDown()

    async def register(self, **overrides):
        return await self.client.post("auth/register", json=self.payload | overrides)

    def subject(self, response):
        self.assertIn(response.status_code, [200, 201], response.text)
        return decode_token(response.json()["access_token"], "access")["sub"]

    async def test_registration_and_all_three_logins_resolve_one_identified_account(self):
        registered = await self.register()
        self.assertEqual(registered.status_code, 201, registered.text)
        user_id = self.subject(registered)
        headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
        profile = (await self.client.get("me", headers=headers)).json()
        self.assertEqual(profile["login"], "new.player")
        self.assertEqual(profile["phone"], "+79991234567")
        async with self.sessions() as session:
            saved_user = await session.scalar(select(User).where(User.login == "new.player"))
            self.assertEqual(saved_user.terms_version, password_auth.settings.terms_version)
            self.assertEqual(saved_user.consent_version, password_auth.settings.consent_version)
            self.assertEqual(saved_user.terms_accepted_at, saved_user.consent_accepted_at)
            self.assertIsNotNone(saved_user.terms_accepted_at)
        self.assertEqual(profile["email"], "playername@gmail.com")
        self.assertEqual([profile[key] for key in ["name", "last_name", "middle_name"]],
                         ["Анна", "Иванова", "Сергеевна"])
        self.assertEqual(profile["account_type"], "player")
        self.assertNotIn("password_hash", profile)
        self.assertNotIn("password", profile)
        async with self.sessions() as session:
            user = await session.scalar(select(User).where(User.login == "new.player"))
            self.assertNotEqual(user.password_hash, self.payload["password"])
            self.assertTrue(verify_club_password(self.payload["password"], user.password_hash))
        password = await self.client.post("auth/login", json={"login": "NEW.PLAYER", "password": "new-password"})
        self.assertEqual(self.subject(password), user_id)
        self.assertEqual([profile["phone_verified"], profile["email_verified"]], [False, False])
        # Registered contacts are unproven: codes and calls need the owner first.
        owner = {"Authorization": "Bearer " + password.json()["access_token"]}
        call_body = {"phone": "+79991234567", "consent_accepted": True}
        self.assertEqual((await self.client.post("auth/call/start", json=call_body)).status_code, 403)
        started = await self.client.post("auth/call/start", json=call_body, headers=owner)
        self.assertEqual(started.status_code, 201, started.text)
        called = await self.client.post("auth/call/status", json={"challenge_id": started.json()["challenge_id"]})
        self.assertEqual(decode_token(called.json()["tokens"]["access_token"], "access")["sub"], user_id)
        mail_body = {"email": "Player.Name+login@googlemail.com", "consent_accepted": True}
        self.assertEqual((await self.client.post("auth/email/start", json=mail_body)).status_code, 403)
        self.mail.assert_not_awaited()
        started = await self.client.post("auth/email/start", json=mail_body, headers=owner)
        self.assertEqual(started.status_code, 201, started.text)
        emailed = await self.client.post("auth/email/verify", json={
            "challenge_id": started.json()["challenge_id"], "code": self.mail.call_args.args[1]})
        self.assertEqual(self.subject(emailed), user_id)
        verified = (await self.client.get("me", headers=owner)).json()
        self.assertEqual([verified["phone_verified"], verified["email_verified"]], [True, True])
        # Once verified, the contacts sign in without a password.
        async with self.sessions() as session:
            await session.execute(text("UPDATE phone_call_challenges SET created_at = created_at - interval '2 minutes'"))
            await session.execute(text("UPDATE email_auth_challenges SET created_at = created_at - interval '2 minutes'"))
            await session.commit()
        again = await self.client.post("auth/call/start", json=call_body)
        self.assertEqual(again.status_code, 201, again.text)
        again = await self.client.post("auth/email/start", json=mail_body)
        self.assertEqual(again.status_code, 201, again.text)
        for tokens in [registered.json(), password.json(), called.json()["tokens"], emailed.json()]:
            refreshed = await self.client.post("auth/refresh", json={"refresh_token": tokens["refresh_token"]})
            self.assertEqual(self.subject(refreshed), user_id)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User).where(User.login.is_not(None))), 1)

    async def test_someone_elses_contacts_never_open_the_squatters_account(self):
        squatter = await self.register(login="squatter", password="squatter-password")
        squatter_id = self.subject(squatter)
        squatter_auth = {"Authorization": "Bearer " + squatter.json()["access_token"]}
        mail_body = {"email": "playername@gmail.com", "consent_accepted": True}
        # The owner of the mailbox cannot be signed in to the squatter's account.
        self.assertEqual((await self.client.post("auth/email/start", json=mail_body)).status_code, 403)
        self.assertEqual((await self.client.post("auth/call/start", json={
            "phone": "+79991234567", "consent_accepted": True})).status_code, 403)
        self.mail.assert_not_awaited()
        self.call.assert_not_awaited()
        # The squatter may ask to verify, but the code goes to the real mailbox.
        pending = await self.client.post("auth/email/start", json=mail_body, headers=squatter_auth)
        self.assertEqual(pending.status_code, 201, pending.text)
        code = self.mail.call_args.args[1]
        # The real owner registers with the same contacts and takes them over.
        owner = await self.register(login="real.owner", password="owner-password")
        self.assertEqual(owner.status_code, 201, owner.text)
        owner_id = self.subject(owner)
        self.assertNotEqual(owner_id, squatter_id)
        async with self.sessions() as session:
            old = await session.get(User, uuid.UUID(squatter_id))
            self.assertEqual([old.phone, old.email], [None, None])
        # The squatter's earlier challenge does not open the owner's account.
        hijack = await self.client.post("auth/email/verify", json={
            "challenge_id": pending.json()["challenge_id"], "code": code})
        self.assertEqual(hijack.status_code, 403, hijack.text)
        owner_auth = {"Authorization": "Bearer " + owner.json()["access_token"]}
        async with self.sessions() as session:
            await session.execute(text("UPDATE email_auth_challenges SET created_at = created_at - interval '2 minutes'"))
            await session.commit()
        started = await self.client.post("auth/email/start", json=mail_body, headers=owner_auth)
        self.assertEqual(started.status_code, 201, started.text)
        confirmed = await self.client.post("auth/email/verify", json={
            "challenge_id": started.json()["challenge_id"], "code": self.mail.call_args.args[1]})
        self.assertEqual(self.subject(confirmed), owner_id)
        # A verified address can no longer be registered by anyone else.
        retry = await self.register(login="squatter2", password="squatter-password")
        self.assertEqual(retry.status_code, 409, retry.text)
        self.assertEqual(retry.json()["detail"], "email already registered")

    async def test_phone_and_email_require_registration_without_contacting_providers(self):
        for path, contact in [("call", {"phone": "+79991234567"}), ("email", {"email": "unregistered@example.test"})]:
            response = await self.client.post(f"auth/{path}/start", json=contact | {"consent_accepted": True})
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json()["detail"], "registration required")
        self.call.assert_not_awaited()
        self.mail.assert_not_awaited()
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)

    async def test_required_fields_reserved_names_and_role_escalation_are_rejected(self):
        for overrides in [
            {"login": "admin"}, {"login": " MODERATOR "}, {"login": "club"}, {"login": "ab"},
            {"password": "short"}, {"phone": "123"}, {"email": "invalid"},
            {"name": " "}, {"last_name": ""}, {"middle_name": "Я" * 81},
            {"account_type": "moderator"}, {"is_payment_admin": True},
        ]:
            with self.subTest(overrides=overrides):
                response = await self.register(**overrides)
                self.assertEqual(response.status_code, 422, response.text)
        for missing in ["login", "password", "phone", "email", "name", "last_name"]:
            response = await self.client.post("auth/register", json={key: value for key, value in self.payload.items() if key != missing})
            self.assertEqual(response.status_code, 422)
        self.assertEqual((await self.register(consent_accepted=False)).status_code, 400)
        self.assertEqual((await self.register(terms_accepted=False)).status_code, 400)
        self.assertEqual((await self.register(middle_name="")).status_code, 201)

    async def test_normalized_contacts_and_login_are_unique_without_merging_accounts(self):
        original = await self.register()
        # Only verified contacts block a newcomer (unverified ones are released).
        async with self.sessions() as session:
            await session.execute(text("UPDATE users SET phone_verified_at = now(), email_verified_at = now()"))
            await session.commit()
        for overrides, field in [
            ({"login": "NEW.PLAYER", "phone": "+79990000001", "email": "other@example.test"}, "login"),
            ({"login": "second", "phone": "+79991234567", "email": "other@example.test"}, "phone"),
            ({"login": "third", "phone": "+79990000002", "email": "playername@googlemail.com"}, "email"),
        ]:
            response = await self.register(**overrides)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"], f"{field} already registered")
        login = await self.client.post("auth/login", json={"login": "new.player", "password": "new-password"})
        self.assertEqual(self.subject(login), self.subject(original))

    async def test_simultaneous_registration_creates_only_one_account(self):
        responses = await asyncio.gather(self.register(), self.register())
        self.assertEqual(sorted(row.status_code for row in responses), [201, 409])
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User).where(User.login == "new.player")), 1)

    async def test_registration_and_password_guessing_are_rate_limited(self):
        self.assertEqual((await self.register()).status_code, 201)
        for _ in range(4):
            self.assertEqual((await self.register()).status_code, 409)
        self.assertEqual((await self.register()).status_code, 429)
        for _ in range(5):
            wrong = await self.client.post("auth/login", json={"login": "new.player", "password": "wrong"})
            self.assertEqual(wrong.status_code, 401)
        self.assertEqual((await self.client.post("auth/login", json={"login": "new.player", "password": "new-password"})).status_code, 429)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(RefreshToken)), 1)

    async def test_deletion_removes_credentials_and_revokes_every_authentication_method(self):
        registered = await self.register()
        old_id = self.subject(registered)
        headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
        self.assertEqual((await self.client.delete("me", headers=headers)).status_code, 204)
        self.assertEqual((await self.client.get("me", headers=headers)).status_code, 401)
        self.assertEqual((await self.client.post("auth/login", json={"login": "new.player", "password": "new-password"})).status_code, 401)
        self.assertEqual((await self.client.post("auth/call/start", json={"phone": "+79991234567", "consent_accepted": True})).status_code, 404)
        self.assertEqual((await self.client.post("auth/email/start", json={"email": "playername@gmail.com", "consent_accepted": True})).status_code, 404)
        self.assertNotEqual(self.subject(await self.register()), old_id)

    async def test_schema_upgrade_is_repeatable_and_registration_works_afterwards(self):
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP TABLE registration_attempts"))
            await conn.execute(text("ALTER TABLE users DROP COLUMN login"))
            await conn.execute(text("ALTER TABLE users DROP COLUMN password_hash"))
        sql = Path("migrations/009_player_registration.sql").read_text()
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        registered = await self.register()
        self.assertEqual(registered.status_code, 201, registered.text)
        with patch.object(init_db, "engine", self.engine), patch.object(init_db, "settings", replace(
            init_db.settings, auto_create_tables=True, auto_seed=False,
        )):
            await init_db.init_database()
            await init_db.init_database()
        login = await self.client.post("auth/login", json={"login": "new.player", "password": "new-password"})
        self.assertEqual(self.subject(login), self.subject(registered))

    async def test_challenges_cannot_create_accounts_when_registration_is_missing(self):
        challenge_id = uuid.uuid4()
        async with self.sessions() as session:
            call = PhoneCallChallenge(phone="+79991234567", provider_check_id="old-call",
                                      expires_at=utcnow() + timedelta(minutes=5))
            session.add(call)
            session.add(EmailAuthChallenge(id=challenge_id, email="unknown@example.test",
                code_hash=hash_secret(f"email:{challenge_id}:123456"), provider_email_id="old-email",
                expires_at=utcnow() + timedelta(minutes=5)))
            await session.commit()
        response = await self.client.post("auth/call/status", json={"challenge_id": str(call.id)})
        self.assertEqual(response.status_code, 404)
        self.call_status.assert_not_awaited()
        response = await self.client.post("auth/email/verify", json={"challenge_id": str(challenge_id), "code": "123456"})
        self.assertEqual(response.status_code, 404)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)

    async def test_clean_start_seeds_reference_data_without_demo_accounts_or_venues(self):
        with patch.object(seed, "settings", replace(seed.settings, demo_catalog_enabled=False)):
            async with self.sessions() as session:
                await seed.seed_database(session)
                await seed.seed_database(session)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)
            self.assertEqual(await session.scalar(select(func.count()).select_from(Club)), 0)
            self.assertEqual(await session.scalar(select(func.count()).select_from(Venue)), 0)
