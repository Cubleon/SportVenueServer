import asyncio
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import func, select, text

from app.api import auth, moderator_auth, venue_submissions
from app.core.config import Settings
from app.core.security import hash_club_password, verify_club_password
from app.db.init_db import upgrade_venue_moderation
from app.domain.enums import AccountType
from app.models import Club, User, VenueSubmission
from app.services.moderator_accounts import LOCAL_TEST_MODERATOR_USER_ID, seed_local_test_moderator
from test_club_accounts import ClubAccountFixture


class ModeratorConfigTests(unittest.TestCase):
    def test_test_credentials_are_limited_to_local_environments(self):
        for env in ['production', 'prod', 'staging', 'unknown']:
            self.assertFalse(replace(Settings(), environment=env, local_test_moderator_enabled=True).allow_local_test_moderator)
        self.assertTrue(replace(Settings(), environment='local', local_test_moderator_enabled=True).allow_local_test_moderator)
        self.assertFalse(replace(Settings(), environment='local', local_test_moderator_enabled=False).allow_local_test_moderator)


class VenueModerationTests(ClubAccountFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.client._transport.app.include_router(moderator_auth.router, prefix='/api/v1')
        self.client._transport.app.include_router(venue_submissions.router, prefix='/api/v1')
        async with self.sessions() as session:
            await seed_local_test_moderator(session)
        response = await self.client.post('auth/moderator/login', json={'login': 'moderator', 'password': 'password'})
        self.assertEqual(response.status_code, 200, response.text)
        self.moderator_tokens = response.json()
        self.moderator_headers = {'Authorization': 'Bearer ' + response.json()['access_token']}
        self.payload = {
            'name': 'Площадка в парке', 'address': 'Москва, Парковая улица, 1', 'city_id': 'moscow',
            'geo_lat': 55.754, 'geo_lng': 37.623, 'sport_ids': ['football', 'tennis'],
            'surface': 'rubber', 'has_lighting': True, 'description': 'Вход со стороны парка', 'is_public': True,
        }

    async def submit(self, **changes):
        response = await self.client.post('venue-submissions', headers=self.headers['player'], json={**self.payload, **changes})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def review(self, row, decision='approve', headers=None):
        return await self.client.post(f"moderator/venue-submissions/{row['id']}/{decision}", headers=headers or self.moderator_headers)

    async def test_pending_approved_and_rejected_visibility_and_private_author_history(self):
        await self.create_catalogue()
        pending = await self.submit(name='  Площадка в парке  ')
        rejected = await self.submit(name='Вторая площадка')
        self.assertEqual(pending['name'], 'Площадка в парке')
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(pending['submitted_by_id'], str(self.ids['player']))
        self.assertIsNone(pending['reviewed_at'])
        public_id = 'public-' + UUID(pending['id']).hex
        self.assertEqual((await self.client.get(f'venues/{public_id}')).status_code, 404)
        self.assertEqual(len((await self.client.get('venues')).json()), 1)
        self.assertEqual((await self.client.get('venue-submissions', headers=self.headers['other_player'])).json(), [])
        self.assertEqual(len((await self.client.get('venue-submissions', headers=self.headers['player'])).json()), 2)
        self.assertEqual(len((await self.client.get('moderator/venue-submissions', headers=self.moderator_headers)).json()), 2)
        approved = await self.review(pending)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()['status'], 'approved')
        self.assertIsNotNone(approved.json()['reviewed_at'])
        self.assertEqual((await self.review(rejected, 'reject')).json()['status'], 'rejected')
        self.assertEqual((await self.client.get('moderator/venue-submissions', headers=self.moderator_headers)).json(), [])
        public = (await self.client.get(f'venues/{public_id}')).json()
        self.assertEqual(public['venue_kind'], 'public')
        self.assertIsNone(public['club_id'])
        self.assertEqual(public['base_price_per_hour'], 0)
        self.assertEqual(public['sport_ids'], ['football', 'tennis'])
        self.assertEqual(public['surface'], 'rubber')
        self.assertTrue(public['has_lighting'])
        for private in ['submitted_by_id', 'reviewed_by_id', 'reviewed_at']:
            self.assertNotIn(private, public)
        self.assertEqual(len((await self.client.get('venues')).json()), 2)
        self.assertEqual(len((await self.client.get('clubs')).json()), 1)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Club)), 1)
            self.assertEqual((await session.get(VenueSubmission, UUID(pending['id']))).reviewed_by_id, LOCAL_TEST_MODERATOR_USER_ID)
        self.assertEqual((await self.client.get('venues', params={'sport_id': 'tennis', 'q': 'парке'})).json()[0]['id'], public_id)
        self.assertEqual((await self.client.get('venues', params={'sport_id': 'missing'})).json(), [])
        self.assertEqual((await self.client.get('venues', params={'city_id': 'other'})).json(), [])
        rejected_id = 'public-' + UUID(rejected['id']).hex
        self.assertEqual((await self.client.get(f'venues/{rejected_id}')).status_code, 404)
        self.assertEqual((await self.client.get('venues/public-invalid')).status_code, 404)
        statuses = {row['status'] for row in (await self.client.get('venue-submissions', headers=self.headers['player'])).json()}
        self.assertEqual(statuses, {'approved', 'rejected'})

    async def test_role_guards_and_no_role_escalation(self):
        row = await self.submit()
        for headers, expected in [(None, 401), (self.headers['player'], 403), (self.headers['owner'], 403)]:
            self.assertEqual((await self.client.get('moderator/venue-submissions', headers=headers)).status_code, expected)
            self.assertEqual((await self.client.post(f"moderator/venue-submissions/{row['id']}/approve", headers=headers)).status_code, expected)
            self.assertEqual((await self.client.post(f"moderator/venue-submissions/{row['id']}/reject", headers=headers)).status_code, expected)
        for headers, expected in [(None, 401), (self.headers['owner'], 403), (self.moderator_headers, 403)]:
            self.assertEqual((await self.client.post('venue-submissions', headers=headers, json=self.payload)).status_code, expected)
            self.assertEqual((await self.client.get('venue-submissions', headers=headers)).status_code, expected)
        self.assertEqual((await self.client.get('club/clubs', headers=self.moderator_headers)).status_code, 403)
        for path, payload in [('auth/call/start', {'account_type': 'moderator', 'phone': '+79991234567', 'consent_accepted': True}),
                              ('auth/email/start', {'account_type': 'moderator', 'email': 'test@example.com', 'consent_accepted': True})]:
            self.assertEqual((await self.client.post(path, json=payload)).status_code, 403)
        with patch.object(auth, 'settings', replace(auth.settings, environment='local', dev_auth_enabled=True)):
            denied = await self.client.post('auth/dev', json={'account_type': 'moderator'})
        self.assertEqual(denied.status_code, 403)
        changed = await self.client.patch('me', headers=self.headers['player'], json={'account_type': 'moderator'})
        self.assertEqual(changed.json()['account_type'], 'player')

    async def test_required_fields_unknown_sports_coordinates_and_club_fields_are_rejected(self):
        for changes in [dict(name='  '), dict(address=' '), dict(geo_lat=91), dict(geo_lng=-181),
                        dict(sport_ids=[]), dict(sport_ids=['missing']), dict(surface='unknown'), dict(city_id='unknown'),
                        dict(is_public=False), dict(club_id='club'), dict(base_price_per_hour=500), dict(status='approved')]:
            response = await self.client.post('venue-submissions', headers=self.headers['player'], json={**self.payload, **changes})
            self.assertEqual(response.status_code, 422, response.text)
        for field in ['name', 'address', 'geo_lat', 'geo_lng', 'sport_ids', 'surface', 'has_lighting', 'is_public']:
            payload = self.payload.copy()
            del payload[field]
            self.assertEqual((await self.client.post('venue-submissions', headers=self.headers['player'], json=payload)).status_code, 422)
        row = await self.submit(sport_ids=['football', 'football'])
        self.assertEqual(row['sport_ids'], ['football'])

    async def test_simultaneous_decisions_publish_at_most_one_venue_and_cannot_be_reversed(self):
        row = await self.submit()
        responses = await asyncio.gather(self.review(row), self.review(row, 'reject'))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        winner = next(response for response in responses if response.status_code == 200).json()['status']
        self.assertEqual((await self.review(row)).status_code, 409)
        self.assertEqual((await self.review(row, 'reject')).status_code, 409)
        self.assertEqual(len((await self.client.get('venues')).json()), 1 if winner == 'approved' else 0)

    async def test_public_venue_cannot_be_reserved_booked_or_used_as_a_paid_game(self):
        row = await self.submit()
        await self.review(row)
        venue_id = 'public-' + UUID(row['id']).hex
        self.venue_id = venue_id
        self.assertEqual((await self.book()).status_code, 404)
        self.assertEqual((await self.client.post(f'venues/{venue_id}/locks', headers=self.headers['player'], json={
            'starts_at': self.start.isoformat(), 'duration_minutes': 60,
        })).status_code, 404)
        self.assertEqual((await self.client.post('games', headers=self.headers['player'], json={
            'venue_id': venue_id, 'sport_id': 'football', 'starts_at': self.start.isoformat(),
            'duration_minutes': 60, 'capacity': 4, 'type': 'open', 'gender_filter': 'any',
        })).status_code, 404)

    async def test_moderator_credentials_refresh_throttling_and_seed_preserves_changed_password(self):
        profile = (await self.client.get('me', headers=self.moderator_headers)).json()
        self.assertEqual(profile['account_type'], 'moderator')
        self.assertNotIn('moderator_password_hash', profile)
        self.assertNotIn('moderator_login', profile)
        refresh = await self.client.post('auth/refresh', json={'refresh_token': self.moderator_tokens['refresh_token']})
        self.assertEqual(refresh.status_code, 200)
        async with self.sessions() as session:
            user = await session.get(User, LOCAL_TEST_MODERATOR_USER_ID)
            self.assertTrue(verify_club_password('password', user.moderator_password_hash))
            user.moderator_password_hash = hash_club_password('changed-password')
            await session.commit()
            await seed_local_test_moderator(session)
            await session.refresh(user)
            self.assertTrue(verify_club_password('changed-password', user.moderator_password_hash))
        response = await self.client.post('auth/moderator/login', json={'login': ' MODERATOR ', 'password': 'changed-password'})
        self.assertEqual(response.status_code, 200)
        wrong = await self.client.post('auth/moderator/login', json={'login': 'moderator', 'password': 'wrong'})
        unknown = await self.client.post('auth/moderator/login', json={'login': 'missing', 'password': 'wrong'})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json(), unknown.json())
        for _ in range(4):
            self.assertEqual((await self.client.post('auth/moderator/login', json={'login': 'moderator', 'password': 'wrong'})).status_code, 401)
        throttled = await self.client.post('auth/moderator/login', json={'login': 'moderator', 'password': 'changed-password'})
        self.assertEqual(throttled.status_code, 429)
        self.assertEqual(throttled.headers['Retry-After'], '60')
        self.assertEqual((await self.client.post('auth/club/login', json={'login': 'moderator', 'password': 'changed-password'})).status_code, 401)

    async def test_repeatable_upgrade_and_sql_migration_preserve_existing_club_and_pending_submission(self):
        await self.create_catalogue()
        row = await self.submit()
        async with self.engine.begin() as conn:
            await conn.execute(text('ALTER TABLE users DROP COLUMN moderator_login'))
            await conn.execute(text('ALTER TABLE users DROP COLUMN moderator_password_hash'))
            await conn.execute(text("UPDATE users SET account_type = 'player' WHERE account_type = 'moderator'"))
            for table in ['users', 'phone_call_challenges', 'email_auth_challenges']:
                await conn.execute(text(f'ALTER TABLE {table} ALTER COLUMN account_type TYPE VARCHAR(6)'))
            await upgrade_venue_moderation(conn)
            await upgrade_venue_moderation(conn)
        sql = Path('migrations/007_venue_moderation.sql').read_text()
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        async with self.sessions() as session:
            self.assertEqual((await session.get(VenueSubmission, UUID(row['id']))).name, self.payload['name'])
            self.assertIsNotNone(await session.get(Club, self.club_id))
            session.add(User(account_type=AccountType.moderator, moderator_login='new-moderator'))
            await session.commit()
