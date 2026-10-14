from dataclasses import replace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from app.services import sms_ru


class SmsRuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = patch.object(
            sms_ru, "settings", replace(sms_ru.settings, sms_ru_api_id="test-key")
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.requests = []

    def provider(self, payload, status_code=200):
        def handle(request):
            self.requests.append(request)
            return httpx.Response(status_code, json=payload)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        return patch.object(sms_ru.httpx, "AsyncClient", return_value=client)

    async def test_start_posts_phone_json_and_public_client_ip(self):
        with self.provider({
            "status": "OK", "status_code": 100, "check_id": "201737-542",
            "call_phone": "78005008275", "call_phone_pretty": "+7 (800) 500-8275",
            "call_phone_html": "<a>untrusted markup</a>",
        }):
            check = await sms_ru.request_call_check("79000000000", "8.8.8.8")
        self.assertEqual(check.check_id, "201737-542")
        self.assertEqual(check.call_phone, "+78005008275")
        request = self.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/callcheck/add")
        self.assertEqual(request.url.query, b"")
        self.assertEqual(parse_qs(request.content.decode()), {
            "api_id": ["test-key"], "json": ["1"],
            "phone": ["79000000000"], "ip": ["8.8.8.8"],
        })

    async def test_non_public_ip_is_omitted_and_pretty_number_can_fall_back(self):
        for ip in (None, "127.0.0.1", "192.168.1.1", "::1", "bad"):
            with self.subTest(ip=ip), self.provider({
                "status": "OK", "status_code": "100", "check_id": "c1",
                "call_phone": "+78005008275",
            }):
                check = await sms_ru.request_call_check("79000000000", ip)
                self.assertEqual(check.call_phone_pretty, "+78005008275")
                self.assertNotIn("ip", parse_qs(self.requests[-1].content.decode()))

    async def test_all_statuses_accept_string_or_numeric_provider_codes(self):
        for value, expected in [(400, "pending"), (401, "confirmed"), (402, "expired")]:
            for code in (value, str(value)):
                with self.subTest(code=code), self.provider({
                    "status": "OK", "status_code": 100, "check_status": code,
                }):
                    self.assertEqual(await sms_ru.get_call_status("check-1"), expected)
                self.assertEqual(self.requests[-1].url.path, "/callcheck/status")
                self.assertEqual(parse_qs(self.requests[-1].content.decode())["check_id"], ["check-1"])

    async def test_bad_start_responses_fail_closed(self):
        valid = {"status": "OK", "status_code": 100, "check_id": "c1", "call_phone": "78005008275"}
        for payload in [[], None, {}, {**valid, "check_id": ""},
                        {**valid, "call_phone": "tel:+7800;123"},
                        {**valid, "status_code": 202}, {**valid, "status": "ERROR"}]:
            with self.subTest(payload=payload), self.provider(payload):
                with self.assertRaises(sms_ru.SmsRuError):
                    await sms_ru.request_call_check("79000000000", None)

    async def test_unknown_status_does_not_confirm(self):
        for code in (None, 100, "OK", 999):
            with self.subTest(code=code), self.provider({
                "status": "OK", "status_code": 100, "check_status": code,
            }):
                with self.assertRaises(sms_ru.SmsRuError):
                    await sms_ru.get_call_status("c1")

    async def test_provider_http_failure_is_sanitized(self):
        with self.provider({"status_text": "test-key"}, 503):
            with self.assertRaisesRegex(sms_ru.SmsRuError, "temporarily unavailable"):
                await sms_ru.get_call_status("c1")

    async def test_missing_api_key_does_not_make_request(self):
        with patch.object(sms_ru, "settings", replace(sms_ru.settings, sms_ru_api_id="")):
            with self.assertRaisesRegex(sms_ru.SmsRuError, "not configured"):
                await sms_ru.get_call_status("c1")
