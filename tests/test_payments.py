import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from test_club_accounts import ClubAccountFixture
from app.api import notifications, payments as payment_api
from app.core.security import create_access_token, utcnow
from app.db.init_db import upgrade_payments
from app.domain.enums import AccountType, BookingStatus, Gender, ShareStatus
from app.models import AuditLog, Booking, BookingShare, Notification, PaymentEmailEvent, RefreshToken, User
from app.services import payments, payment_worker
from app.services.workflows import load_booking


class PaymentTests(ClubAccountFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        app = self.client._transport.app
        for module in [payment_api, notifications]:
            app.include_router(module.router, prefix="/api/v1")
        await self.create_catalogue()
        await self.publish()
        self.ids['admin'] = uuid4()
        self.ids['third'] = uuid4()
        async with self.sessions() as session:
            session.add_all([User(id=self.ids['admin'], is_payment_admin=True, name='Администратор'),
                             User(id=self.ids['third'], name='Третий')])
            from app.models import Venue
            venue = await session.get(Venue, self.venue_id)
            venue.base_price_per_hour = 1700
            await session.commit()
        for role in ['admin', 'third']:
            token, _ = create_access_token(str(self.ids[role]))
            self.headers[role] = {'Authorization': f'Bearer {token}'}

    async def booking(self, mode='split', players=3):
        result = await self.client.post('bookings', headers=self.headers['player'], json={
            'venue_id': self.venue_id, 'starts_at': self.start.isoformat(), 'duration_minutes': 60,
            'players': players, 'payment_mode': mode,
        })
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    async def join(self, booking, role='other_player'):
        return await self.client.post(f"bookings/{booking['id']}/shares", headers=self.headers[role],
                                      json={'invite_token': booking['invite_token']})

    async def claim(self, booking, share_id, role='player'):
        return await self.client.post(f"bookings/{booking['id']}/shares/{share_id}/claim",
            headers=self.headers[role], json={'payer_name': 'Игрок П.'})

    async def admin(self, share_id, action='confirm', **body):
        return await self.client.post(f'admin/shares/{share_id}/{action}', headers=self.headers['admin'], json=body)

    async def get_booking(self, booking, role='player', invite_token=None):
        return await self.client.get(f"bookings/{booking['id']}", headers=self.headers.get(role),
                                     params={'invite_token': invite_token} if invite_token else None)

    async def club_decision(self, booking, status='confirmed', role='owner'):
        return await self.client.post(f"club/bookings/{booking['id']}/decision", headers=self.headers[role],
                                      json={'status': status})

    async def game(self, **extra):
        result = await self.client.post('games', headers=self.headers['player'], json={
            'venue_id': self.venue_id, 'starts_at': self.start.isoformat(), 'duration_minutes': 60,
            'capacity': 3, 'sport_id': 'football', 'type': 'open', **extra,
        })
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    async def test_exact_amounts_private_codes_and_no_automatic_payment(self):
        booking = await self.booking()
        self.assertEqual([s['amount'] for s in booking['shares']], [568, 566, 566])
        self.assertEqual([s['status'] for s in booking['shares']], ['unpaid', 'open', 'open'])
        self.assertEqual(booking['my_share_id'], booking['shares'][0]['id'])
        self.assertEqual(booking['status'], 'collecting_shares')
        self.assertEqual(len({s['code'] for s in booking['shares']}), 3)
        for role in ('third', 'owner', None):
            self.assertEqual((await self.get_booking(booking, role)).status_code, 404)
            self.assertEqual((await self.get_booking(booking, role, 'wrong')).status_code, 404)
        self.assertEqual((await self.get_booking(booking, None, booking['invite_token'])).status_code, 200)
        stranger = (await self.get_booking(booking, 'third', booking['invite_token'])).json()
        self.assertNotIn('invite_token', stranger)
        self.assertIsNone(stranger['my_share_id'])
        self.assertTrue(all(s['code'] is None for s in stranger['shares']))
        self.assertIsNone(stranger['shares'][1]['user_id'])
        for body in (None, {}, {'invite_token': ''}, {'invite_token': 'wrong'}, {'invite_token': 'чужой'}):
            denied = await self.client.post(f"bookings/{booking['id']}/shares", headers=self.headers['third'], json=body)
            self.assertEqual(denied.status_code, 403, denied.text)
        joined = await self.join(booking)
        self.assertEqual(joined.status_code, 201, joined.text)
        joined_detail = await self.get_booking(booking, 'other_player')
        self.assertEqual(joined_detail.status_code, 200, joined_detail.text)
        self.assertNotIn('invite_token', joined_detail.json())
        self.assertEqual((await self.join(booking, 'third')).status_code, 201)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'collecting_shares')
        self.assertEqual((await self.join(booking)).status_code, 409)
        self.assertTrue(all(not s['is_paid'] for s in joined.json()['shares']))
        self.assertEqual(sum(s['code'] is not None for s in joined.json()['shares']), 1)
        async with self.sessions() as session:
            from app.models import Venue
            (await session.get(Venue, self.venue_id)).base_price_per_hour = 5000
            await session.commit()
        self.assertEqual((await self.get_booking(booking)).json()['total_price'], 1700)

    async def test_claim_reject_reclaim_confirm_and_audit_are_idempotent(self):
        booking = await self.booking(mode='full')
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        share = booking['shares'][0]
        self.assertEqual(len(booking['shares']), 1)
        self.assertEqual(share['amount'], 1700)
        self.assertEqual((await self.claim(booking, share['id'], 'other_player')).status_code, 403)
        for _ in range(2):
            result = await self.claim(booking, share['id'])
            self.assertEqual(result.status_code, 200)
            self.assertFalse(result.json()['shares'][0]['is_paid'])
        for role in ['player', 'owner']:
            self.assertEqual((await self.client.post(f"admin/shares/{share['id']}/confirm",
                headers=self.headers[role])).status_code, 403)
        rejected = await self.admin(share['id'], 'reject', note='Проверьте код')
        self.assertEqual(rejected.json()['status'], 'not_found')
        self.assertEqual((await self.get_booking(booking)).json()['shares'][0]['note'], 'Проверьте код')
        self.assertEqual((await self.claim(booking, share['id'])).status_code, 200)
        results = await asyncio.gather(self.admin(share['id']), self.admin(share['id']))
        self.assertEqual([r.status_code for r in results], [200, 200])
        saved = (await self.get_booking(booking)).json()
        self.assertEqual(saved['status'], 'confirmed')
        self.assertTrue(saved['shares'][0]['is_paid'])
        async with self.sessions() as session:
            events = list(await session.scalars(select(PaymentEmailEvent.event_type)))
            self.assertEqual(events.count('claim'), 2)
            self.assertEqual(events.count('confirmed'), 1)
            logs = list(await session.scalars(select(AuditLog).where(AuditLog.entity_id == share['id'])))
            self.assertEqual(len(logs), 4)
            self.assertTrue(any(log.payload['note'] == 'Проверьте код' for log in logs))
        profile = await self.client.get('me', headers=self.headers['admin'])
        self.assertTrue(profile.json()['is_payment_admin'])
        profile = await self.client.patch('me', headers=self.headers['player'], json={'is_payment_admin': True})
        self.assertFalse(profile.json()['is_payment_admin'])

    async def test_unclaimed_payment_can_be_confirmed_by_admin(self):
        booking = await self.booking(mode='full')
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        response = await self.admin(booking['shares'][0]['id'])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'confirmed')

    async def test_last_place_race_and_release_preserve_slot_and_share_identity(self):
        booking = await self.booking(players=2)
        results = await asyncio.gather(self.join(booking), self.join(booking, 'third'))
        self.assertEqual(sorted(r.status_code for r in results), [201, 409])
        winner = 'other_player' if results[0].status_code == 201 else 'third'
        saved = (await self.get_booking(booking, winner)).json()
        share_id = saved['my_share_id']
        response = await self.client.post(f"bookings/{booking['id']}/shares/{share_id}/release", headers=self.headers[winner])
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        share = next(s for s in saved['shares'] if s['id'] == share_id)
        self.assertEqual(share['status'], 'open')
        self.assertIsNone(share['user_id'])
        self.assertEqual((await self.join(booking, winner)).status_code, 201)
        self.assertEqual((await self.claim(booking, share_id, winner)).status_code, 200)
        self.assertEqual((await self.client.post(f"bookings/{booking['id']}/shares/{share_id}/release",
            headers=self.headers[winner])).status_code, 409)

    async def test_deadline_expiry_refunds_and_slot_reuse_survive_repeated_cancel(self):
        booking = await self.booking(players=2)
        await self.join(booking)
        other_id = (await self.get_booking(booking, 'other_player')).json()['my_share_id']
        await self.claim(booking, other_id, 'other_player')
        await self.admin(booking['shares'][0]['id'])
        # A fully claimed booking waits, then a rejected transfer expires it.
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=2)):
            await payments.process_due_bookings(self.sessions)
            saved = (await self.get_booking(booking)).json()
            self.assertEqual(saved['status'], 'awaiting_confirmation')
            self.assertEqual((await self.claim(booking, other_id, 'other_player')).status_code, 409)
            rejected = await self.admin(other_id, 'reject')
            self.assertEqual(rejected.status_code, 200, rejected.text)
        saved = (await self.get_booking(booking)).json()
        self.assertEqual(saved['status'], 'expired')
        self.assertEqual([s['status'] for s in saved['shares']], ['refund_due', 'not_found'])
        replacement = await self.booking(mode='full')
        for _ in range(2):
            await self.client.post(f"bookings/{booking['id']}/cancel", headers=self.headers['player'])
        blocked = await self.client.post('bookings', headers=self.headers['third'], json={
            'venue_id': self.venue_id, 'starts_at': self.start.isoformat(), 'duration_minutes': 60, 'players': 2})
        self.assertEqual(blocked.status_code, 409)
        queue = await self.client.get('admin/shares?status=refund_due', headers=self.headers['admin'])
        self.assertEqual(len(queue.json()), 1)
        response = await self.admin(booking['shares'][0]['id'], 'refunded', note='СБП возврат')
        self.assertEqual(response.json()['status'], 'refunded')
        self.assertIsNotNone(response.json()['refunded_at'])
        self.assertEqual((await self.admin(booking['shares'][0]['id'], 'refunded')).status_code, 200)
        self.assertNotEqual(replacement['id'], booking['id'])

    async def test_deadline_with_open_place_expires_pending_share(self):
        booking = await self.booking()
        await self.claim(booking, booking['shares'][0]['id'])
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=2)):
            await payments.process_due_bookings(self.sessions)
            saved = (await self.get_booking(booking)).json()
            self.assertEqual(saved['status'], 'expired')
            self.assertEqual(saved['shares'][0]['status'], 'refund_due')
            self.assertEqual((await self.join(booking)).status_code, 409)
        self.assertEqual((await self.admin(booking['shares'][0]['id'])).status_code, 409)

    async def test_all_pending_waits_only_until_one_hour_and_final_confirmation_works(self):
        booking = await self.booking(mode='full')
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        await self.claim(booking, booking['shares'][0]['id'])
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=2)):
            await payments.process_due_bookings(self.sessions)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'awaiting_confirmation')
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=1)):
            await payments.process_due_bookings(self.sessions)
        saved = (await self.get_booking(booking)).json()
        self.assertEqual(saved['status'], 'expired')
        self.assertEqual(saved['shares'][0]['status'], 'refund_due')

    async def test_final_pending_confirmation_during_grace_confirms_booking(self):
        booking = await self.booking(mode='full')
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        await self.claim(booking, booking['shares'][0]['id'])
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=1, minutes=30)):
            result = await self.admin(booking['shares'][0]['id'])
            self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'confirmed')

    async def test_game_booking_links_approval_capacity_and_reapplication(self):
        game = await self.game(type='approval', capacity=2)
        booking = {'id': game['booking_id'], 'invite_token': game['invite_token']}
        self.assertEqual(game['my_share']['status'], 'unpaid')
        self.assertEqual((await self.join(booking)).status_code, 201)
        pending = await self.client.get(f"games/{game['id']}", headers=self.headers['other_player'])
        self.assertIsNone(pending.json()['my_share'])
        self.assertEqual(pending.json()['free_places'], 1)
        self.assertEqual(pending.json()['participants'][-1]['status'], 'pending')
        self.assertEqual((await self.client.post(f"games/{game['id']}/join", headers=self.headers['third'])).status_code, 201)
        path = f"games/{game['id']}/participants/{self.ids['other_player']}/approve"
        self.assertEqual((await self.client.post(path, headers=self.headers['third'])).status_code, 403)
        approved = await self.client.post(path, headers=self.headers['player'])
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()['free_places'], 0)
        path = f"games/{game['id']}/participants/{self.ids['third']}/approve"
        self.assertEqual((await self.client.post(path, headers=self.headers['player'])).status_code, 409)
        path = f"games/{game['id']}/participants/{self.ids['third']}/reject"
        rejected = await self.client.post(path, headers=self.headers['player'])
        self.assertNotIn(str(self.ids['third']), [p['user_id'] for p in rejected.json()['participants']])
        self.assertEqual((await self.client.post(f"games/{game['id']}/leave", headers=self.headers['other_player'])).status_code, 200)
        self.assertEqual((await self.client.post(f"games/{game['id']}/join", headers=self.headers['third'])).status_code, 201)
        self.assertEqual((await self.client.post(f"games/{game['id']}/leave", headers=self.headers['third'])).status_code, 200)

    async def test_open_game_join_via_booking_creates_participant_and_cancel_hides_feed(self):
        game = await self.game()
        booking = {'id': game['booking_id'], 'invite_token': game['invite_token']}
        denied = await self.client.post(f"bookings/{booking['id']}/shares", headers=self.headers['other_player'])
        self.assertEqual(denied.status_code, 403, denied.text)
        joined = await self.join(booking)
        self.assertEqual(joined.status_code, 201, joined.text)
        detail = (await self.client.get(f"games/{game['id']}", headers=self.headers['other_player'])).json()
        self.assertIsNotNone(detail['my_share'])
        await self.client.post(f"bookings/{booking['id']}/cancel", headers=self.headers['player'])
        self.assertEqual((await self.client.get('games')).json(), [])
        self.assertEqual((await self.client.get(f"games/{game['id']}", headers=self.headers['third'])).status_code, 200)
        self.assertEqual((await self.client.post(f"games/{game['id']}/join", headers=self.headers['third'])).status_code, 409)
        history = (await self.client.get('bookings', headers=self.headers['other_player'])).json()
        self.assertEqual(history[0]['status'], 'cancelled')

    async def test_organizer_payment_does_not_charge_other_players_and_gender_only_blocks_join(self):
        game = await self.game(payment='organizer', gender_filter='women')
        self.assertEqual(game['price_per_person'], 0)
        async with self.sessions() as session:
            (await session.get(User, self.ids['other_player'])).gender = Gender.male
            await session.commit()
        detail = await self.client.get(f"games/{game['id']}", headers=self.headers['other_player'])
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len((await self.client.get('games')).json()), 1)
        result = await self.client.post(f"games/{game['id']}/join", headers=self.headers['other_player'])
        self.assertEqual(result.status_code, 409)
        self.assertIn('женщин', result.json()['detail'])
        result = await self.client.post(f"games/{game['id']}/join", headers=self.headers['third'])
        self.assertEqual(result.status_code, 201, result.text)
        self.assertIsNone(result.json()['my_share'])
        self.assertEqual((await self.client.post(f"games/{game['id']}/leave", headers=self.headers['third'])).status_code, 200)
        await self.client.post(f"bookings/{game['booking_id']}/cancel", headers=self.headers['player'])
        response = await self.client.post('games', headers=self.headers['third'], json={
            'venue_id': self.venue_id, 'sport_id': 'football', 'capacity': 2, 'type': 'open', 'payment': 'free',
            'starts_at': self.start.isoformat(), 'duration_minutes': 60})
        self.assertEqual(response.status_code, 422)

    async def test_notifications_reminders_read_all_are_private_and_deduplicated(self):
        booking = await self.booking(mode='full')
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=5)):
            await payments.process_due_bookings(self.sessions)
            await payments.process_due_bookings(self.sessions)
        rows = (await self.client.get('notifications', headers=self.headers['player'])).json()
        self.assertEqual([r['type'] for r in rows], ['pay_reminder'])
        self.assertIsNone(rows[0]['read_at'])
        self.assertEqual((await self.client.get('notifications', headers=self.headers['third'])).json(), [])
        self.assertEqual((await self.client.post('notifications/read-all', headers=self.headers['player'])).status_code, 204)
        self.assertIsNotNone((await self.client.get('notifications', headers=self.headers['player'])).json()[0]['read_at'])
        await self.admin(booking['shares'][0]['id'])
        rows = (await self.client.get('notifications', headers=self.headers['player'])).json()
        self.assertIn('share_confirmed', [r['type'] for r in rows])

    async def test_delete_account_refunds_cancels_anonymizes_and_revokes_tokens(self):
        booking = await self.booking()
        await self.join(booking)
        async with self.sessions() as session:
            user = await session.get(User, self.ids['player'])
            user.phone = '+79000000000'
            user.email = 'delete@example.test'
            user.name = 'Удалить'
            session.add(RefreshToken(user_id=user.id, token_hash='delete-token', expires_at=utcnow() + timedelta(days=1)))
            await session.commit()
        await self.claim(booking, booking['shares'][0]['id'])
        response = await self.client.delete('me', headers=self.headers['player'])
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual((await self.client.get('me', headers=self.headers['player'])).status_code, 401)
        saved = (await self.get_booking(booking, 'other_player')).json()
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['shares'][0]['status'], 'refund_due')
        async with self.sessions() as session:
            user = await session.get(User, self.ids['player'])
            self.assertIsNone(user.phone)
            self.assertIsNone(user.email)
            self.assertIsNone(user.name)
            self.assertIsNotNone(user.deleted_at)
            token = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == 'delete-token'))
            self.assertIsNotNone(token.revoked_at)
            self.assertEqual(await session.scalar(select(func.count()).select_from(AuditLog)), 3)

    async def test_delete_participant_releases_only_its_place(self):
        booking = await self.booking()
        await self.join(booking)
        response = await self.client.delete('me', headers=self.headers['other_player'])
        self.assertEqual(response.status_code, 204, response.text)
        saved = (await self.get_booking(booking)).json()
        self.assertEqual(saved['status'], 'collecting_shares')
        self.assertEqual(sum(s['status'] == 'open' for s in saved['shares']), 2)

    async def test_payment_info_defaults_to_test_and_uses_complete_server_config(self):
        response = await self.client.get('payment-info', headers=self.headers['player'])
        self.assertEqual(response.json()['method'], 'test')
        cfg = replace(payment_api.settings, payment_sbp_link='https://qr.nspk.ru/test', payment_qr_payload='payload',
                      payment_recipient_name='ИП Тест', payment_bank_name='Банк')
        with patch.object(payment_api, 'settings', cfg):
            response = await self.client.get('payment-info', headers=self.headers['player'])
            self.assertEqual(response.json()['method'], 'sbp_static')
            self.assertEqual(response.json()['qr_payload'], 'payload')
        self.assertEqual((await self.client.get('payment-info')).status_code, 401)

    async def test_email_events_attempt_once_and_failure_preserves_status(self):
        booking = await self.booking(mode='full')
        share_id = booking['shares'][0]['id']
        await self.claim(booking, share_id)
        cfg = replace(payment_worker.settings, payment_admin_email='admin@example.test', public_app_url='https://app.test')
        with patch.object(payment_worker, 'settings', cfg), patch.object(payment_worker, 'send_payment_message', new_callable=AsyncMock) as send:
            send.side_effect = RuntimeError('SMTP unavailable')
            with self.assertLogs('app.services.payment_worker', level='ERROR'):
                await payment_worker.send_pending_emails(self.sessions)
            await payment_worker.send_pending_emails(self.sessions)
            self.assertEqual(send.await_count, 1)
            self.assertIn('/#/admin/payments', send.await_args.args[2])
            self.assertIn('Москва', send.await_args.args[2])
        self.assertEqual((await self.get_booking(booking)).json()['shares'][0]['status'], 'pending_confirmation')

    async def test_repeatable_migration_backfills_legacy_without_inventing_payments(self):
        booking = await self.booking()
        async with self.engine.begin() as conn:
            await conn.execute(text('DROP TABLE notifications, payment_email_events'))
            await conn.execute(text('ALTER TABLE booking_shares DROP CONSTRAINT ck_share_owner'))
            await conn.execute(text("DELETE FROM booking_shares WHERE user_id IS NULL"))
            await conn.execute(text("UPDATE booking_shares SET status = 'joined'"))
            await conn.execute(text('ALTER TABLE booking_shares DROP COLUMN code'))
            await conn.execute(text('ALTER TABLE booking_shares DROP COLUMN position'))
            await conn.execute(text('ALTER TABLE bookings DROP COLUMN deadline_at'))
            await conn.execute(text("UPDATE bookings SET status = 'confirmed'"))
            await upgrade_payments(conn)
            await upgrade_payments(conn)
        await self.engine.dispose()
        async with self.sessions() as session:
            saved = await load_booking(session, UUID(booking['id']))
            self.assertEqual(saved.status, BookingStatus.collecting_shares)
            self.assertEqual(sorted(s.amount for s in saved.shares), [566, 567, 567])
            self.assertEqual(sum(s.status == ShareStatus.open for s in saved.shares), 2)
            self.assertEqual(saved.deadline_at, self.start - timedelta(hours=2))
        # Exercise the exact deployment SQL independently of the Python helper.
        sql = Path('migrations/008_payments_pilot.sql').read_text()
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)

    async def test_delete_waits_for_inflight_join_then_releases_its_place(self):
        booking = await self.booking()
        joined = asyncio.Event()
        release = asyncio.Event()
        original = payments.assign_share

        async def delayed_assign(session, row, user):
            share = await original(session, row, user)
            joined.set()
            await release.wait()
            return share

        with patch.object(payments, 'assign_share', side_effect=delayed_assign):
            join_task = asyncio.create_task(self.join(booking))
            await asyncio.wait_for(joined.wait(), 5)
            delete_task = asyncio.create_task(self.client.delete('me', headers=self.headers['other_player']))
            # Yield to the deletion request while the joining transaction holds
            # its shared account lock, then let the join commit.
            await asyncio.sleep(0.05)
            self.assertFalse(delete_task.done())
            release.set()
            self.assertEqual((await join_task).status_code, 201)
            result = await asyncio.wait_for(delete_task, 5)
            self.assertEqual(result.status_code, 204, result.text)
        saved = (await self.get_booking(booking)).json()
        self.assertEqual(sum(s['status'] == 'open' for s in saved['shares']), 2)

    async def test_developer_payment_admin_is_separate_persistent_and_local_only(self):
        from app.api import auth
        with patch.object(auth, 'settings', replace(auth.settings, environment='local', dev_auth_enabled=True)):
            one = await self.client.post('auth/dev/payment-admin')
            two = await self.client.post('auth/dev/payment-admin')
            normal = await self.client.post('auth/dev')
        self.assertEqual(one.status_code, 200, one.text)
        from app.core.security import decode_token
        admin_id = decode_token(one.json()['access_token'], 'access')['sub']
        self.assertEqual(admin_id, decode_token(two.json()['access_token'], 'access')['sub'])
        self.assertNotEqual(admin_id, decode_token(normal.json()['access_token'], 'access')['sub'])
        for environment in ['production', 'staging', 'unknown']:
            with patch.object(auth, 'settings', replace(auth.settings, environment=environment, dev_auth_enabled=True)):
                self.assertEqual((await self.client.post('auth/dev/payment-admin')).status_code, 404)

    async def test_legacy_clock_deadline_and_confirmed_booking_survive_timer(self):
        booking = await self.booking(mode='full')
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        async with self.sessions() as session:
            from app.models import Venue
            (await session.get(Venue, self.venue_id)).managed_schedule = False
            await session.commit()
        # 03:00 UTC is 06:00 Moscow wall time. Legacy starts have the UTC suffix
        # but store that Moscow hour, so deadline 04:00 is already in the past.
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=4)):
            await payments.process_due_bookings(self.sessions)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'expired')

    async def test_club_decision_and_cancellation_cutoff_are_separate_from_payment(self):
        booking = await self.booking(mode='full')
        self.assertEqual(booking['club_status'], 'pending')
        self.assertEqual(booking['free_cancel_until'],
                         (self.start - timedelta(hours=24)).isoformat().replace('+00:00', 'Z'))
        updated = await self.client.patch(f'club/clubs/{self.club_id}', headers=self.headers['owner'],
                                          json={'free_cancel_hours': 2, 'confirmation_cutoff_minutes': 90})
        self.assertEqual(updated.status_code, 200, updated.text)
        share_id = booking['shares'][0]['id']
        self.assertEqual((await self.admin(share_id)).status_code, 200)
        self.assertEqual((await self.get_booking(booking)).json()['status'], 'awaiting_confirmation')
        pending = await self.client.get('club/bookings', headers=self.headers['owner'])
        self.assertEqual([row['id'] for row in pending.json()], [booking['id']])
        self.assertEqual((await self.club_decision(booking, role='other_owner')).status_code, 404)
        completed = (await self.club_decision(booking)).json()
        self.assertEqual(completed['status'], 'confirmed')
        self.assertIsNotNone(completed['club_confirmed_at'])
        self.assertEqual(completed['free_cancel_until'], booking['free_cancel_until'])
        self.assertEqual(completed['club_response_deadline_at'], booking['club_response_deadline_at'])

    async def test_club_timeout_and_rejection_return_full_amount(self):
        for reject in (True, False):
            booking = await self.booking(mode='full')
            share = booking['shares'][0]
            self.assertEqual((await self.admin(share['id'])).status_code, 200)
            if reject:
                self.assertEqual((await self.club_decision(booking, 'rejected')).status_code, 200)
            else:
                with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=1)):
                    await payments.process_due_bookings(self.sessions)
            saved = (await self.get_booking(booking)).json()
            self.assertEqual((saved['status'], saved['club_status']), ('cancelled', 'rejected'))
            self.assertEqual(saved['shares'][0]['refund_amount'], share['amount'])
        self.assertEqual((await self.booking(mode='full'))['status'], 'collecting_shares')

    async def test_refused_paid_place_can_be_taken_again_without_losing_refund(self):
        booking = await self.booking(players=2)
        other = (await self.join(booking)).json()
        share_id = other['my_share_id']
        self.assertEqual((await self.admin(share_id)).status_code, 200)
        path = f"bookings/{booking['id']}/shares/{share_id}/refuse"
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=30)):
            self.assertEqual((await self.client.post(path, headers=self.headers['third'])).status_code, 403)
            for _ in range(2):
                refused = await self.client.post(path, headers=self.headers['other_player'])
                self.assertEqual(refused.status_code, 200, refused.text)
                self.assertEqual(refused.json()['my_refunds'][0]['refund_amount'], 850)
                self.assertIsNone(refused.json()['my_share_id'])
        rejoined = await self.join(booking)
        self.assertEqual(rejoined.status_code, 201, rejoined.text)
        self.assertNotEqual(rejoined.json()['my_share_id'], share_id)
        self.assertEqual(rejoined.json()['my_refunds'][0]['id'], share_id)
        self.assertEqual((await self.admin(share_id, 'refunded')).status_code, 200)

    async def test_late_organizer_cancel_deducts_only_reported_expenses(self):
        booking = await self.booking(players=2)
        other_id = (await self.join(booking)).json()['my_share_id']
        organizer_id = booking['shares'][0]['id']
        self.assertEqual((await self.club_decision(booking)).status_code, 200)
        for share_id in (organizer_id, other_id):
            self.assertEqual((await self.admin(share_id)).status_code, 200)
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=3)):
            cancelled = await self.client.post(f"bookings/{booking['id']}/cancel", headers=self.headers['player'])
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual([row['refund_amount'] for row in cancelled.json()['shares']], [None, 850])
        self.assertEqual((await self.admin(organizer_id, 'refunded')).status_code, 409)
        expenses = await self.client.get('club/refund-expenses', headers=self.headers['owner'])
        self.assertEqual(expenses.status_code, 200, expenses.text)
        self.assertEqual([row['share_id'] for row in expenses.json()], [organizer_id])
        report_path = f"club/bookings/{booking['id']}/shares/{organizer_id}/expenses"
        self.assertEqual((await self.client.post(report_path, headers=self.headers['other_owner'],
                                                json={'expenses': 250})).status_code, 404)
        self.assertEqual((await self.client.post(report_path, headers=self.headers['owner'],
                                                json={'expenses': 250})).status_code, 204)
        refund = await self.admin(organizer_id, 'refunded')
        self.assertEqual(refund.json()['refund_amount'], 600)

    async def test_unreported_late_refusal_expenses_default_to_full_refund(self):
        booking = await self.booking(players=2)
        paid = (await self.join(booking)).json()['my_share_id']
        await self.admin(paid)
        with patch.object(payments, 'utcnow', return_value=self.start - timedelta(hours=3)):
            refused = await self.client.post(f"bookings/{booking['id']}/shares/{paid}/refuse",
                                             headers=self.headers['other_player'])
        self.assertEqual(refused.status_code, 200, refused.text)
        self.assertIsNone(refused.json()['my_refunds'][0]['refund_amount'])
        with patch.object(payments, 'utcnow', return_value=self.start + timedelta(days=4)):
            await payments.process_due_bookings(self.sessions)
        refund = await self.admin(paid, 'refunded')
        self.assertEqual(refund.json()['refund_amount'], 850)

    async def test_visibility_applies_to_bookings_and_games_and_records_changes(self):
        await self.client.patch('me', headers=self.headers['player'], json={'name': 'Анна'})
        game = await self.game()
        booking = {'id': game['booking_id']}

        async def game_for(role):
            return (await self.client.get(f"games/{game['id']}", headers=self.headers[role])).json()

        self.assertIsNone((await game_for('other_player'))['participants'][0]['initial'])
        self.assertNotIn('invite_token', await game_for('other_player'))
        organizer_game = await game_for('player')
        self.assertIsNotNone(organizer_game['participants'][0]['name'])
        self.assertEqual(organizer_game['invite_token'], game['invite_token'])
        organizer_feed = (await self.client.get('games', headers=self.headers['player'])).json()
        self.assertEqual(organizer_feed[0]['invite_token'], game['invite_token'])
        outsider_feed = (await self.client.get('games', headers=self.headers['other_player'])).json()
        self.assertNotIn('invite_token', outsider_feed[0])
        invited = await self.get_booking(booking, 'other_player', game['invite_token'])
        self.assertIsNone(invited.json()['shares'][0]['name'])
        for visibility in (True, False):
            result = await self.client.patch('me', headers=self.headers['player'],
                                             json={'show_public_profile': visibility})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['show_public_profile'], visibility)
            self.assertEqual((await game_for('other_player'))['participants'][0]['name'] is not None, visibility)
            anonymous = (await self.client.get('games')).json()
            self.assertIsNone(anonymous[0]['participants'][0]['name'])
            self.assertNotIn('invite_token', anonymous[0])
        async with self.sessions() as session:
            logs = list(await session.scalars(select(AuditLog).where(AuditLog.action == 'profile.visibility')
                                             .order_by(AuditLog.created_at)))
            self.assertEqual([item.payload['show_public_profile'] for item in logs], [True, False])
            self.assertTrue(all(item.created_at for item in logs))

    async def test_startup_upgrade_uses_packaged_migration(self):
        from app.db import init_db
        booking = await self.booking()
        with patch.object(init_db, 'engine', self.engine), patch.object(init_db, 'settings',
                replace(init_db.settings, auto_create_tables=True, auto_seed=False)):
            await init_db.init_database()
        self.assertEqual((await self.get_booking(booking)).status_code, 200)
