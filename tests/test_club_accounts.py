import asyncio
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from fastapi import FastAPI
import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth, bookings, catalog, club, club_auth, email_auth, games, users
from app.core.security import create_access_token, create_refresh_token, decode_token, utcnow
from app.db import init_db
from app.db.session import Base, get_session
from app.domain.enums import AccountType
from app.models import City, Club, EmailAuthChallenge, PhoneCallChallenge, RefreshToken, Sport, User, Venue
from app.services.sms_ru import CallCheck, CallStatus


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for isolated Postgres schemas")
class ClubAccountFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "club_test_" + uuid.uuid4().hex
        self.engine = create_async_engine(os.environ["TEST_DATABASE_URL"],
            connect_args={"server_settings": {"search_path": self.schema}})
        async with self.engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.ids = {key: uuid.uuid4() for key in ["owner", "other_owner", "player", "other_player"]}
        async with self.sessions() as session:
            session.add_all([
                City(id="moscow", name="Москва", timezone="Europe/Moscow", center_lat=55.75, center_lng=37.62),
                Sport(id="football", name="Футбол", icon="⚽", color="#00C853", sort_order=10),
                Sport(id="tennis", name="Теннис", icon="🎾", color="#ABCDEF", sort_order=20),
                *[User(id=value, account_type=AccountType.club if "owner" in key else AccountType.player)
                  for key, value in self.ids.items()],
            ])
            await session.commit()

        async def session_dependency():
            async with self.sessions() as session:
                yield session
        app = FastAPI()
        for module in [auth, email_auth, users, club, club_auth, catalog, bookings, games]:
            app.include_router(module.router, prefix="/api/v1")
        app.dependency_overrides[get_session] = session_dependency
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1")
        self.headers = {}
        for key, value in self.ids.items():
            token, _ = create_access_token(str(value))
            self.headers[key] = {"Authorization": f"Bearer {token}"}
        self.start = datetime.combine(utcnow().date() + timedelta(days=2), time(6), tzinfo=timezone.utc)
        self.club_id = None
        self.venue_id = None

    async def asyncTearDown(self):
        await self.client.aclose()
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def create_catalogue(self):
        response = await self.client.post("club/clubs", headers=self.headers["owner"], json={
            "name": "Клуб на карте", "address": "Москва, Спортивная, 1", "geo_lat": 55.75,
            "geo_lng": 37.62, "description": "Новый клуб", "city_id": "moscow",
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.club_id = response.json()["id"]
        response = await self.client.post(f"club/clubs/{self.club_id}/venues", headers=self.headers["owner"], json={
            "name": "Поле 1", "sport_ids": ["football"], "base_price_per_hour": 3000,
            "capacity_min": 2, "capacity_max": 12, "cancellation_policy": "За сутки",
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.venue_id = response.json()["id"]
        self.assertTrue(response.json()["managed_schedule"])
        return response.json()

    async def publish(self, start=None, end=None, **extra):
        start = start or self.start
        end = end or self.start + timedelta(hours=3)
        return await self.client.post(f"club/venues/{self.venue_id}/availability", headers=self.headers["owner"], json={
            "starts_at": start.isoformat(), "ends_at": end.isoformat(), **extra,
        })

    async def book(self, start=None, role="player", duration=60):
        return await self.client.post("bookings", headers=self.headers[role], json={
            "venue_id": self.venue_id, "starts_at": (start or self.start).isoformat(),
            "duration_minutes": duration, "players": 4, "payment_mode": "full",
        })

    async def slots(self, day=None, duration=60):
        return await self.client.get(f"venues/{self.venue_id}/slots", params={
            "day": (day or self.start.date()).isoformat(), "duration_minutes": duration,
        })


class ClubAccountTests(ClubAccountFixture):
    async def test_logout_revokes_only_the_presented_refresh_token(self):
        user_id = self.ids['player']
        async with self.sessions() as session:
            tokens = []
            for _ in range(2):
                token, token_hash, expires_at = create_refresh_token(str(user_id))
                session.add(RefreshToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at))
                tokens.append({'refresh_token': token})
            await session.commit()

        invalid = await self.client.post('auth/logout', json={'refresh_token': 'invalid'})
        self.assertEqual(invalid.status_code, 401)
        for _ in range(2):
            logged_out = await self.client.post('auth/logout', json=tokens[0])
            self.assertEqual(logged_out.status_code, 204, logged_out.text)
            self.assertEqual(logged_out.content, b'')
        self.assertEqual((await self.client.post('auth/refresh', json=tokens[0])).status_code, 401)
        self.assertEqual((await self.client.post('auth/refresh', json=tokens[1])).status_code, 200)

    async def test_owner_catalogue_is_public_and_accounts_cannot_edit_other_clubs(self):
        venue = await self.create_catalogue()
        self.assertEqual(venue["cancellation_policy"], "За сутки")
        public = (await self.client.get("clubs")).json()
        self.assertIn(self.club_id, [item["id"] for item in public])
        self.assertEqual(public[0]["sport_ids"], ["football"])
        self.assertEqual(public[0]["min_price_per_hour"], 3000)
        for key in ["clubs", "venues"]:
            self.assertEqual(len((await self.client.get(f"club/{key}", headers=self.headers["owner"])).json()), 1)
            self.assertEqual((await self.client.get(f"club/{key}", headers=self.headers["other_owner"])).json(), [])
            self.assertEqual((await self.client.get(f"club/{key}", headers=self.headers["player"])).status_code, 403)
            self.assertEqual((await self.client.get(f"club/{key}")).status_code, 401)
        for path, payload in [
            (f"club/clubs/{self.club_id}", {"name": "Чужой клуб"}),
            (f"club/venues/{self.venue_id}", {"base_price_per_hour": 1}),
        ]:
            self.assertEqual((await self.client.patch(path, json=payload, headers=self.headers["other_owner"])).status_code, 404)
            self.assertEqual((await self.client.patch(path, json=payload, headers=self.headers["player"])).status_code, 403)
        changed = await self.client.patch(f"club/clubs/{self.club_id}", headers=self.headers["owner"], json={
            "name": "Обновленный клуб", "geo_lat": 55.77,
        })
        self.assertEqual(changed.status_code, 200)
        updated = await self.client.patch(f"club/venues/{self.venue_id}", headers=self.headers["owner"], json={
            "sport_ids": ["tennis"], "base_price_per_hour": 4000,
        })
        self.assertEqual(updated.json()["club_name"], "Обновленный клуб")
        self.assertEqual(updated.json()["sport_ids"], ["tennis"])
        self.assertEqual(updated.json()["geo_lat"], 55.77)

    async def test_validation_and_role_cannot_be_changed_through_profile(self):
        await self.create_catalogue()
        for payload in [
            {"capacity_min": 20}, {"sport_ids": ["missing"]}, {"base_price_per_hour": 0},
            {"name": "   "}, {"sport_ids": []},
        ]:
            response = await self.client.patch(f"club/venues/{self.venue_id}", headers=self.headers["owner"], json=payload)
            self.assertEqual(response.status_code, 422, response.text)
        response = await self.client.patch("me", headers=self.headers["player"], json={"account_type": "club"})
        self.assertEqual(response.json()["account_type"], "player")
        self.assertEqual((await self.book(role="owner")).status_code, 403)
        self.assertEqual((await self.client.post(f"venues/{self.venue_id}/locks", headers=self.headers["owner"], json={
            "starts_at": self.start.isoformat(), "duration_minutes": 60,
        })).status_code, 403)

    async def test_only_published_windows_can_be_locked_booked_or_used_for_games(self):
        await self.create_catalogue()
        self.assertEqual((await self.slots()).json(), [])
        self.assertEqual((await self.book()).status_code, 409)
        published = await self.publish()
        self.assertEqual(published.status_code, 201, published.text)
        rows = (await self.slots()).json()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(item["is_available"] for item in rows))
        self.assertEqual(rows[1]["starts_at"], (self.start + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"))
        self.assertEqual((await self.book(start=self.start - timedelta(minutes=30))).status_code, 409)
        self.assertEqual((await self.book(start=self.start + timedelta(hours=2, minutes=30))).status_code, 409)
        booked = await self.book()
        self.assertEqual(booked.status_code, 201, booked.text)
        self.assertEqual(booked.json()["total_price"], 3000)
        self.assertFalse((await self.slots()).json()[0]["is_available"])
        self.assertEqual((await self.book(start=self.start + timedelta(minutes=30), role="other_player")).status_code, 409)
        game = await self.client.post("games", headers=self.headers["other_player"], json={
            "venue_id": self.venue_id, "sport_id": "football", "capacity": 4,
            "type": "open", "starts_at": (self.start + timedelta(hours=1)).isoformat(), "duration_minutes": 60,
        })
        self.assertEqual(game.status_code, 201, game.text)
        self.assertEqual((await self.book(start=self.start + timedelta(hours=1))).status_code, 409)
        delete = await self.client.delete(f"club/venues/{self.venue_id}/availability/{published.json()['id']}", headers=self.headers["owner"])
        self.assertEqual(delete.status_code, 409)

    async def test_published_intervals_overlap_and_delete_protects_active_locks(self):
        await self.create_catalogue()
        first = await self.publish()
        self.assertEqual((await self.publish(start=self.start + timedelta(minutes=30))).status_code, 409)
        second = await self.publish(start=self.start + timedelta(hours=3), end=self.start + timedelta(hours=4))
        self.assertEqual(second.status_code, 201)
        # Adjacent windows can supply a 90-minute booking crossing their boundary.
        cross = await self.client.post(f"venues/{self.venue_id}/locks", headers=self.headers["player"], json={
            "starts_at": (self.start + timedelta(hours=2, minutes=30)).isoformat(), "duration_minutes": 90,
        })
        self.assertEqual(cross.status_code, 201, cross.text)
        for window in [first, second]:
            path = f"club/venues/{self.venue_id}/availability/{window.json()['id']}"
            self.assertEqual((await self.client.delete(path, headers=self.headers["other_owner"])).status_code, 404)
            self.assertEqual((await self.client.delete(path, headers=self.headers["owner"])).status_code, 409)
        third = await self.publish(start=self.start + timedelta(hours=5), end=self.start + timedelta(hours=6))
        path = f"club/venues/{self.venue_id}/availability/{third.json()['id']}"
        self.assertEqual((await self.client.delete(path, headers=self.headers["owner"])).status_code, 204)
        self.assertEqual((await self.client.delete(path, headers=self.headers["owner"])).status_code, 404)

    async def test_moscow_date_and_midnight_windows_use_local_day(self):
        await self.create_catalogue()
        local_day = self.start.date()
        # 00:30 Moscow is 21:30 UTC on the previous date.
        start = datetime.combine(local_day - timedelta(days=1), time(21, 30), tzinfo=timezone.utc)
        self.assertEqual((await self.publish(start=start, end=start + timedelta(hours=2))).status_code, 201)
        rows = (await self.slots(day=local_day)).json()
        self.assertEqual(len(rows), 3)
        self.assertEqual(datetime.fromisoformat(rows[0]["starts_at"]), start)
        self.assertEqual((await self.slots(day=local_day - timedelta(days=1))).json(), [])

    async def test_concurrent_first_booking_and_publication_are_serialized(self):
        await self.create_catalogue()
        published = await asyncio.gather(self.publish(), self.publish())
        self.assertEqual(sorted(item.status_code for item in published), [201, 409])
        results = await asyncio.gather(self.book(), self.book(start=self.start + timedelta(minutes=30), role="other_player"))
        self.assertEqual(sorted(item.status_code for item in results), [201, 409])

    async def test_invalid_schedule_intervals_are_rejected_without_publication(self):
        await self.create_catalogue()
        for start, end in [
            (self.start, self.start),
            (self.start + timedelta(minutes=10), self.start + timedelta(hours=2)),
            (self.start, self.start + timedelta(days=8)),
            (self.start.replace(tzinfo=None), (self.start + timedelta(hours=2)).replace(tzinfo=None)),
            (self.start - timedelta(days=3), self.start - timedelta(days=2)),
        ]:
            self.assertEqual((await self.publish(start, end)).status_code, 422)
        self.assertEqual((await self.client.get(f"club/venues/{self.venue_id}/availability", headers=self.headers["owner"])).json(), [])

    async def test_stale_concurrent_cancel_cannot_free_a_rebooked_slot(self):
        await self.create_catalogue()
        self.assertEqual((await self.publish()).status_code, 201)
        original = await self.book()
        cancel_path = "bookings/" + original.json()["id"] + "/cancel"
        stale_loaded = asyncio.Event()
        release_stale = asyncio.Event()
        original_load = bookings.load_booking
        gate_first = True

        async def load_with_delayed_first_cancel(session, booking_id, **kwargs):
            nonlocal gate_first
            loaded = await original_load(session, booking_id, **kwargs)
            if gate_first:
                gate_first = False
                stale_loaded.set()
                await release_stale.wait()
            return loaded

        with patch.object(bookings, "load_booking", side_effect=load_with_delayed_first_cancel):
            stale_cancel = asyncio.create_task(self.client.post(cancel_path, headers=self.headers["player"]))
            await asyncio.wait_for(stale_loaded.wait(), timeout=5)
            try:
                cancelled = await self.client.post(cancel_path, headers=self.headers["player"])
                self.assertEqual(cancelled.status_code, 200)
                replacement = await self.book(role="other_player")
                self.assertEqual(replacement.status_code, 201, replacement.text)
            finally:
                release_stale.set()
            self.assertEqual((await stale_cancel).status_code, 200)
        self.assertEqual((await self.book()).status_code, 409)
        self.assertFalse((await self.slots()).json()[0]["is_available"])

    async def test_extended_ui_durations_are_bookable_and_priced(self):
        await self.create_catalogue()
        self.assertEqual((await self.publish(end=self.start + timedelta(hours=8))).status_code, 201)
        for duration, offset in [(150, 0), (240, 4)]:
            rows = await self.slots(duration=duration)
            self.assertEqual(rows.status_code, 200)
            self.assertTrue(rows.json())
            booked = await self.book(start=self.start + timedelta(hours=offset), duration=duration)
            self.assertEqual(booked.status_code, 201, booked.text)
            self.assertEqual(booked.json()["total_price"], 3000 * duration // 60)
        self.assertEqual((await self.slots(duration=75)).status_code, 422)

    async def test_club_developer_signin_is_disabled_while_player_signin_works(self):
        with patch.object(auth, "settings", replace(auth.settings, environment="local", dev_auth_enabled=True)):
            player = await self.client.post("auth/dev")
            owner = await self.client.post("auth/dev", json={"account_type": "club"})
        self.assertEqual(player.status_code, 200)
        self.assertEqual(owner.status_code, 403)
        self.assertEqual(decode_token(player.json()["access_token"], "access")["sub"], str(auth.DEV_USER_ID))

    async def test_phone_club_signin_and_legacy_club_challenges_are_rejected(self):
        with patch.object(auth, "request_call_check") as provider, patch.object(auth, "get_call_status") as status_provider:
            started = await self.client.post("auth/call/start", json={
                "phone": "+79000000000", "consent_accepted": True, "account_type": "club",
            })
            self.assertEqual(started.status_code, 403)
            provider.assert_not_awaited()
            challenge = PhoneCallChallenge(phone="+79000000000", account_type=AccountType.club,
                provider_check_id="old-check", expires_at=utcnow() + timedelta(minutes=4))
            async with self.sessions() as session:
                session.add(challenge)
                await session.commit()
            verified = await self.client.post("auth/call/status", json={"challenge_id": str(challenge.id)})
            self.assertEqual(verified.status_code, 403)
            status_provider.assert_not_awaited()

    async def test_email_club_signin_and_legacy_club_challenges_are_rejected(self):
        from app.core.security import hash_secret
        with patch.object(email_auth, "send_login_code") as mail:
            started = await self.client.post("auth/email/start", json={
                "email": "club@example.test", "consent_accepted": True, "account_type": "club",
            })
            self.assertEqual(started.status_code, 403)
            mail.assert_not_awaited()
        challenge_id = uuid.uuid4()
        async with self.sessions() as session:
            session.add(EmailAuthChallenge(id=challenge_id, email="club@example.test", account_type=AccountType.club,
                code_hash=hash_secret(f"email:{challenge_id}:123456"), provider_email_id="old-email",
                expires_at=utcnow() + timedelta(minutes=4)))
            await session.commit()
        verified = await self.client.post("auth/email/verify", json={"challenge_id": str(challenge_id), "code": "123456"})
        self.assertEqual(verified.status_code, 403)

    async def test_explicit_migration_is_repeatable(self):
        await self.create_catalogue()
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP TABLE venue_availability"))
            await conn.execute(text("ALTER TABLE users DROP COLUMN account_type CASCADE"))
            await conn.execute(text("ALTER TABLE users ADD CONSTRAINT old_phone_unique UNIQUE(phone)"))
            await conn.execute(text("ALTER TABLE phone_call_challenges DROP COLUMN account_type"))
            await conn.execute(text("ALTER TABLE email_auth_challenges DROP COLUMN account_type"))
            await conn.execute(text("ALTER TABLE clubs DROP COLUMN owner_user_id"))
            await conn.execute(text("ALTER TABLE venues DROP COLUMN managed_schedule"))
            await conn.execute(text("ALTER TABLE venues DROP COLUMN cancellation_policy"))
        sql = Path("migrations/004_club_accounts.sql").read_text()
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        async with self.sessions() as session:
            # A restored legacy club remains on the map, and no account is lost.
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)
            self.assertEqual((await session.get(Club, self.club_id)).name, "Клуб на карте")
            self.assertFalse((await session.get(Venue, self.venue_id)).managed_schedule)
            session.add_all([
                User(phone="+79000000002", account_type=AccountType.player),
                User(phone="+79000000002", account_type=AccountType.club),
            ])
            await session.commit()

    async def test_upgrade_preserves_existing_clubs_and_players_and_allows_shared_contact(self):
        # Recreate pre-feature columns/indexes while preserving a real legacy row.
        async with self.sessions() as session:
            session.add(User(phone="+79000000001", email="legacy@example.test", name="Старый игрок"))
            session.add(Club(id="legacy", city_id="moscow", name="Старый клуб", address="Москва", geo_lat=55.7, geo_lng=37.6, venues=[
                Venue(id="legacy_venue", name="Старая площадка", capacity_min=2, capacity_max=12, base_price_per_hour=2000),
            ]))
            await session.commit()
        async with self.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE users DROP COLUMN account_type CASCADE"))
            await conn.execute(text("DROP INDEX ix_users_phone"))
            await conn.execute(text("CREATE UNIQUE INDEX ix_users_phone ON users(phone)"))
            await conn.execute(text("ALTER TABLE phone_call_challenges DROP COLUMN account_type"))
            await conn.execute(text("ALTER TABLE email_auth_challenges DROP COLUMN account_type"))
            await conn.execute(text("ALTER TABLE clubs DROP COLUMN owner_user_id"))
            await conn.execute(text("ALTER TABLE venues DROP COLUMN managed_schedule"))
            await conn.execute(text("ALTER TABLE venues DROP COLUMN cancellation_policy"))
        with patch.object(init_db, "engine", self.engine), patch.object(init_db, "settings", replace(init_db.settings, auto_create_tables=True, auto_seed=False)):
            await init_db.init_database()
            await init_db.init_database()
        async with self.sessions() as session:
            old = await session.scalar(select(User).where(User.phone == "+79000000001"))
            self.assertEqual(old.name, "Старый игрок")
            self.assertEqual(old.account_type, AccountType.player)
            venue = await session.get(Venue, "legacy_venue")
            self.assertFalse(venue.managed_schedule)
            session.add(User(phone=old.phone, email=old.email, account_type=AccountType.club))
            await session.commit()
