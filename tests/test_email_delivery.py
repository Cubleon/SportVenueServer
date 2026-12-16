from dataclasses import replace
import smtplib
import ssl
import unittest
from unittest.mock import patch
import uuid

from pydantic import ValidationError

from app.core.security import normalize_email
from app.schemas import EmailStartIn, EmailVerifyIn
from app.services import email


class EmailDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config_patch = patch.object(email, "settings", replace(
            email.settings, environment="local", login_smtp_host="", smtp_host="smtp.gmail.com", smtp_port=587,
            smtp_username="sender@gmail.com", smtp_password="abcd efgh ijkl mnop", smtp_from_name="SportVenue",
        ))
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.challenge_id = uuid.uuid4()

    async def test_starttls_precedes_auth_and_sends_both_message_formats(self):
        with patch.object(email.smtplib, "SMTP") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.send_message.return_value = {}
            message_id = await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)
        smtp_class.assert_called_once_with("smtp.gmail.com", 587, timeout=10)
        calls = [call[0] for call in smtp.mock_calls]
        self.assertLess(calls.index("starttls"), calls.index("login"))
        self.assertLess(calls.index("login"), calls.index("send_message"))
        context = smtp.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        smtp.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(message["From"], "SportVenue <sender@gmail.com>")
        self.assertEqual(message["To"], "user@gmail.com")
        self.assertEqual(message["Message-ID"], message_id)
        self.assertLessEqual(len(message_id), 80)
        self.assertIn("012345", message.get_body(preferencelist=("plain",)).get_content())
        self.assertIn("012345", message.get_body(preferencelist=("html",)).get_content())
        self.assertIn("5 мин.", message.get_body(preferencelist=("plain",)).get_content())
        self.assertEqual(smtp.send_message.call_args.kwargs, {"from_addr": "sender@gmail.com", "to_addrs": ["user@gmail.com"]})

    async def test_port_465_uses_certificate_checked_ssl(self):
        with patch.object(email, "settings", replace(email.settings, smtp_port=465)), patch.object(email.smtplib, "SMTP_SSL") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.send_message.return_value = {}
            await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)
        smtp.starttls.assert_not_called()
        smtp.login.assert_called_once()
        context = smtp_class.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    async def test_production_login_uses_dedicated_smtp_without_payment_credentials(self):
        config = replace(email.settings, environment="production", login_smtp_host="smtp.example.test",
                         login_smtp_username="login@example.test", login_smtp_password="dedicated-password")
        with patch.object(email, "settings", config), patch.object(email.smtplib, "SMTP_SSL") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.send_message.return_value = {}
            await email.send_login_code("user@example.test", "012345", 5, self.challenge_id)
            smtp_class.assert_called_once()
            self.assertEqual(smtp_class.call_args.args, ("smtp.example.test", 465))
            smtp.login.assert_called_once_with("login@example.test", "dedicated-password")
        with patch.object(email, "settings", replace(config, login_smtp_host="")), \
                patch.object(email.smtplib, "SMTP") as smtp_class:
            with self.assertRaisesRegex(email.EmailDeliveryError, "not configured"):
                await email.send_login_code("user@example.test", "012345", 5, self.challenge_id)
            smtp_class.assert_not_called()

    async def test_missing_credentials_never_connect(self):
        for overrides in [{"smtp_password": ""}, {"smtp_password": "   "}, {"smtp_username": ""}]:
            with self.subTest(overrides=overrides), patch.object(email, "settings", replace(email.settings, **overrides)), patch.object(email.smtplib, "SMTP") as smtp:
                with self.assertRaisesRegex(email.EmailDeliveryError, "not configured"):
                    await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)
                smtp.assert_not_called()

    async def test_authentication_failures_are_sanitized(self):
        with patch.object(email.smtplib, "SMTP") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"abcdefghijklmnop 012345 private data")
            with self.assertRaises(email.EmailDeliveryError) as raised:
                await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)
        self.assertEqual(str(raised.exception), "email delivery failed")
        smtp.send_message.assert_not_called()

    async def test_tls_failure_never_authenticates(self):
        with patch.object(email.smtplib, "SMTP") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.starttls.side_effect = smtplib.SMTPNotSupportedError("TLS unavailable")
            with self.assertRaises(email.EmailDeliveryError):
                await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)
        smtp.login.assert_not_called()
        smtp.send_message.assert_not_called()

    async def test_connection_timeout_is_sanitized(self):
        with patch.object(email.smtplib, "SMTP", side_effect=TimeoutError("private data")):
            with self.assertRaisesRegex(email.EmailDeliveryError, "email delivery failed"):
                await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)

    async def test_refused_recipient_does_not_count_as_delivery(self):
        with patch.object(email.smtplib, "SMTP") as smtp_class:
            smtp = smtp_class.return_value.__enter__.return_value
            smtp.send_message.return_value = {"user@gmail.com": (550, b"Rejected")}
            with self.assertRaisesRegex(email.EmailDeliveryError, "email delivery failed"):
                await email.send_login_code("user@gmail.com", "012345", 5, self.challenge_id)

    def test_gmail_aliases_share_identity_without_rewriting_delivery_address(self):
        for value in [" User.Name+app@GMAIL.com ", "username@googlemail.com", "username@gmail.com"]:
            self.assertEqual(normalize_email(value), "username@gmail.com")
        self.assertEqual(normalize_email(" User@Example.com "), "user@example.com")
        self.assertEqual(EmailStartIn(email=" User.Name+app@GMAIL.com ", consent_accepted=True).email, "user.name+app@gmail.com")

    def test_invalid_addresses_and_non_six_digit_codes_are_rejected(self):
        for value in ["bad", "a@@gmail.com", "a@gmail.com\nBcc: x@example.com", ".a@example.com", "a..b@example.com", "a@-bad.com", "+tag@gmail.com"]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                EmailStartIn(email=value, consent_accepted=True)
        for value in ["12345", "1234567", "abcdef", "123456\n", "１２３４５６", 123456]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                EmailVerifyIn(challenge_id=self.challenge_id, code=value)
