import asyncio
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import uuid

from sqlalchemy import func, select, text, update

from app.api import club
from app.core.security import create_access_token, utcnow
from app.db import init_db
from app.domain.enums import AccountType, BookingStatus, GameStatus, SlotStatus
from app.models import Booking, Club, Game, SlotLock, TimeSlot, User, Venue, VenueAvailability
from app.services import slots
from test_club_accounts import ClubAccountFixture


class ClubDeletionTests(ClubAccountFixture):
    async def remove(self, resource="venues", item_id=None, role="owner"):
        target = item_id or (self.venue_id if resource == "venues" else self.club_id)
        headers = self.headers.get(role, {})
        return await self.client.delete(f"club/{resource}/{target}", headers=headers)

    async def create_game(self):
        response = await self.client.post("games", headers=self.headers["player"], json={
            "venue_id": self.venue_id, "sport_id": "football", "starts_at": self.start.isoformat(),
            "duration_minutes": 60, "capacity": 2, "type": "open", "gender_filter": "any",
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def test_only_owner_can_delete_and_repeated_delete_is_not_found(self):
        await self.create_catalogue()
        for resource in ["clubs", "venues"]:
            for role, expected in [("anonymous", 401), ("player", 403), ("other_owner", 404)]:
                response = await self.remove(resource, role=role)
                self.assertEqual(response.status_code, expected, response.text)
        published = await self.publish()
        self.assertEqual(published.status_code, 201)
        self.assertEqual((await self.remove()).status_code, 204)
        self.assertEqual((await self.remove()).status_code, 404)
        self.assertEqual((await self.client.get("venues")).json(), [])
        self.assertEqual((await self.client.get("club/venues", headers=self.headers["owner"])).json(), [])
        public_club = (await self.client.get("clubs")).json()[0]
        self.assertEqual(public_club["sport_ids"], [])
        self.assertIsNone(public_club["min_price_per_hour"])
        async with self.sessions() as session:
            self.assertIsNotNone((await session.get(Venue, self.venue_id)).deleted_at)
            self.assertIsNone((await session.get(Club, self.club_id)).deleted_at)
            self.assertEqual(await session.scalar(select(func.count()).select_from(VenueAvailability)), 1)

    async def test_club_deletion_hides_all_venues_without_deleting_account(self):
        await self.create_catalogue()
        extra = await self.client.post(f"club/clubs/{self.club_id}/venues", headers=self.headers["owner"], json={
            "name": "Второе поле", "sport_ids": ["tennis"], "base_price_per_hour": 2000,
            "capacity_min": 2, "capacity_max": 4,
        })
        self.assertEqual(extra.status_code, 201, extra.text)
        await self.client.patch("club/account", headers=self.headers["owner"], json={"club_name": "Мой аккаунт"})
        self.assertEqual((await self.remove("clubs")).status_code, 204)
        self.assertEqual((await self.remove("clubs")).status_code, 404)
        for path in ["clubs", "venues", "club/clubs", "club/venues"]:
            response = await self.client.get(path, headers=self.headers["owner"])
            self.assertEqual(response.json(), [], response.text)
        self.assertEqual((await self.client.get(f"venues/{self.venue_id}")).status_code, 404)
        self.assertEqual((await self.slots()).status_code, 404)
        self.assertEqual((await self.book()).status_code, 404)
        self.assertEqual((await self.publish()).status_code, 404)
        self.assertEqual((await self.client.patch(f"club/clubs/{self.club_id}", headers=self.headers["owner"], json={"name": "Вернуть"})).status_code, 404)
        self.assertEqual((await self.client.get("me", headers=self.headers["owner"])).json()["club_name"], "Мой аккаунт")
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 4)
            venues = list(await session.scalars(select(Venue)))
            self.assertEqual(len(venues), 2)
            self.assertTrue(all(venue.deleted_at is not None for venue in venues))

    async def test_future_booking_blocks_deletion_until_cancelled(self):
        await self.create_catalogue()
        await self.publish()
        booked = await self.book()
        self.assertEqual(booked.status_code, 201, booked.text)
        for resource in ["venues", "clubs"]:
            self.assertEqual((await self.remove(resource)).status_code, 409)
        cancelled = await self.client.post(f"bookings/{booked.json()['id']}/cancel", headers=self.headers["player"])
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual((await self.remove("clubs")).status_code, 204)
        history = await self.client.get("bookings", headers=self.headers["player"])
        self.assertEqual(history.json()[0]["id"], booked.json()["id"])

    async def test_active_hold_blocks_but_expired_or_released_holds_do_not(self):
        await self.create_catalogue()
        await self.publish()
        held = await self.client.post(f"venues/{self.venue_id}/locks", headers=self.headers["player"], json={
            "starts_at": self.start.isoformat(), "duration_minutes": 60,
        })
        self.assertEqual(held.status_code, 201, held.text)
        self.assertEqual((await self.remove()).status_code, 409)
        self.assertEqual((await self.remove("clubs")).status_code, 409)
        async with self.sessions() as session:
            lock = await session.get(SlotLock, uuid.UUID(held.json()["id"]))
            lock.expires_at = utcnow() - timedelta(seconds=1)
            session.add(SlotLock(time_slot_id=lock.time_slot_id, user_id=self.ids["player"],
                expires_at=utcnow() + timedelta(minutes=1), released_at=utcnow()))
            await session.commit()
        self.assertEqual((await self.remove()).status_code, 204)

    async def test_finished_booking_remains_readable_after_venue_deletion(self):
        await self.create_catalogue()
        await self.publish()
        booked = (await self.book()).json()
        async with self.sessions() as session:
            booking = await session.get(Booking, uuid.UUID(booked["id"]))
            slot = await session.get(TimeSlot, booking.time_slot_id)
            slot.starts_at = utcnow() - timedelta(hours=2)
            slot.ends_at = utcnow() - timedelta(hours=1)
            await session.commit()
        self.assertEqual((await self.remove()).status_code, 204)
        for path in ["bookings", f"bookings/{booked['id']}"]:
            response = await self.client.get(path, headers=self.headers["player"])
            self.assertEqual(response.status_code, 200, response.text)
            row = response.json()[0] if isinstance(response.json(), list) else response.json()
            self.assertEqual(row["venue"]["id"], self.venue_id)

    async def test_future_game_blocks_even_when_its_booking_is_cancelled(self):
        await self.create_catalogue()
        await self.publish()
        game = await self.create_game()
        async with self.sessions() as session:
            row = await session.get(Game, uuid.UUID(game["id"]))
            booking = await session.get(Booking, row.booking_id)
            booking.status = BookingStatus.cancelled
            await session.commit()
        self.assertEqual((await self.remove()).status_code, 409)

    async def test_archived_game_history_is_personal_and_cannot_be_revived(self):
        await self.create_catalogue()
        await self.publish()
        game = await self.create_game()
        joined = await self.client.post(f"games/{game['id']}/join", headers=self.headers["other_player"], json={})
        self.assertEqual(joined.status_code, 201, joined.text)
        outsider = uuid.uuid4()
        async with self.sessions() as session:
            row = await session.get(Game, uuid.UUID(game["id"]))
            row.status = GameStatus.cancelled
            booking = await session.get(Booking, row.booking_id)
            booking.status = BookingStatus.cancelled
            session.add(User(id=outsider, account_type=AccountType.player))
            booking_id = str(booking.id)
            await session.commit()
        self.assertEqual((await self.remove("clubs")).status_code, 204)
        self.assertEqual((await self.client.get("games")).json(), [])
        token, _ = create_access_token(str(outsider))
        outsiders = {"Authorization": f"Bearer {token}"}
        for headers, expected in [({}, 401), (self.headers["owner"], 403)]:
            response = await self.client.get("games?include_my_history=true", headers=headers)
            self.assertEqual(response.status_code, expected)
        own = await self.client.get("games?include_my_history=true", headers=self.headers["player"])
        self.assertEqual([item["id"] for item in own.json()], [game["id"]], own.text)
        self.assertEqual((await self.client.get("games?include_my_history=true", headers=outsiders)).json(), [])
        self.assertEqual((await self.client.get(f"games/{game['id']}")).status_code, 401)
        self.assertEqual((await self.client.get(f"games/{game['id']}", headers=outsiders)).status_code, 200)
        self.assertEqual((await self.client.post(f"games/{game['id']}/join", headers=outsiders, json={})).status_code, 409)
        self.assertEqual((await self.client.post(f"bookings/{booking_id}/shares", headers=outsiders,
                                                json={'invite_token': game['invite_token']})).status_code, 409)

    async def test_migration_and_auto_upgrade_are_repeatable_and_preserve_deletions(self):
        await self.create_catalogue()
        async with self.engine.begin() as conn:
            for table in ["clubs", "venues"]:
                await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN deleted_at"))
        sql = Path("migrations/006_club_deletion.sql").read_text()
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        async with self.sessions() as session:
            self.assertIsNone((await session.get(Club, self.club_id)).deleted_at)
        self.assertEqual((await self.remove("clubs")).status_code, 204)
        async with self.engine.begin() as conn:
            await init_db.upgrade_club_deletion(conn)
            await init_db.upgrade_club_deletion(conn)
        self.assertEqual((await self.client.get("clubs")).json(), [])

    async def test_booking_waiting_on_deletion_cannot_use_stale_venue(self):
        await self.create_catalogue()
        await self.publish()
        reached = asyncio.Event()
        original = slots.lock_club_record
        async def observed(*args, **kwargs):
            reached.set()
            return await original(*args, **kwargs)
        async with self.sessions() as session:
            await session.scalar(select(Club).where(Club.id == self.club_id).with_for_update())
            with patch.object(slots, "lock_club_record", observed):
                task = asyncio.create_task(self.book())
                await asyncio.wait_for(reached.wait(), 3)
                await session.execute(update(Club).where(Club.id == self.club_id).values(deleted_at=utcnow()))
                await session.execute(update(Venue).where(Venue.id == self.venue_id).values(deleted_at=utcnow()))
                await session.commit()
                response = await asyncio.wait_for(task, 3)
        self.assertEqual(response.status_code, 404, response.text)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Booking)), 0)

    async def test_venue_creation_waiting_on_deleted_club_is_rejected(self):
        await self.create_catalogue()
        reached = asyncio.Event()
        original = club.lock_club_record
        async def observed(*args, **kwargs):
            reached.set()
            return await original(*args, **kwargs)
        async with self.sessions() as session:
            row = await session.scalar(select(Club).where(Club.id == self.club_id).with_for_update())
            with patch.object(club, "lock_club_record", observed):
                task = asyncio.create_task(self.client.post(f"club/clubs/{self.club_id}/venues", headers=self.headers["owner"], json={
                    "name": "Поздняя площадка", "sport_ids": ["football"], "base_price_per_hour": 2000,
                    "capacity_min": 2, "capacity_max": 4,
                }))
                await asyncio.wait_for(reached.wait(), 3)
                row.deleted_at = utcnow()
                await session.commit()
                response = await asyncio.wait_for(task, 3)
        self.assertEqual(response.status_code, 404, response.text)
