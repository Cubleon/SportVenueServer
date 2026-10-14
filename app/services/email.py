import asyncio
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
import smtplib
import ssl
from uuid import UUID

import certifi

from app.core.config import settings


class EmailDeliveryError(RuntimeError):
    pass


def _send_login_code(email: str, code: str, valid_minutes: int, challenge_id: UUID) -> str:
    password = "".join(settings.smtp_password.split())
    if not settings.smtp_host or not settings.smtp_username or not password:
        raise EmailDeliveryError("email delivery is not configured")

    # Keep the existing delivery marker column compatible with SMTP message IDs.
    message_id = f"<{challenge_id}@gmail.com>"
    try:
        message = EmailMessage()
        message["From"] = formataddr((settings.smtp_from_name, settings.smtp_username))
        message["To"] = email
        message["Subject"] = "Код для входа в SportVenue"
        message["Message-ID"] = message_id
        message.set_content(
            f"Ваш код для входа в SportVenue: {code}\n\n"
            f"Код действует {valid_minutes} мин. и может быть использован один раз.\n"
            "Никому не сообщайте код. Если вы не запрашивали вход, проигнорируйте письмо."
        )
        message.add_alternative(
            '<div lang="ru" style="font-family:Arial,sans-serif;color:#17212b;max-width:480px;margin:auto;padding:32px">'
            '<h2>Вход в SportVenue</h2><p>Ваш код для входа:</p>'
            f'<p style="font-size:32px;font-weight:bold;letter-spacing:8px">{escape(code)}</p>'
            f'<p>Код действует {valid_minutes} мин. и может быть использован один раз.</p>'
            '<p>Никому не сообщайте код. Если вы не запрашивали вход, проигнорируйте письмо.</p></div>',
            subtype="html",
        )
        context = ssl.create_default_context(cafile=certifi.where())
        if settings.smtp_port == 465:
            connection = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10, context=context)
        else:
            connection = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
        with connection as smtp:
            if settings.smtp_port != 465:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
            smtp.login(settings.smtp_username, password)
            refused = smtp.send_message(message, from_addr=settings.smtp_username, to_addrs=[email])
            if refused:
                raise EmailDeliveryError("email delivery failed")
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        # SMTP replies can contain credentials or recipient details. Never
        # forward them to the client or enable SMTP protocol debug logging.
        raise EmailDeliveryError("email delivery failed") from exc
    return message_id


async def send_login_code(email: str, code: str, valid_minutes: int, challenge_id: UUID) -> str:
    # SMTP is blocking; keep it off the FastAPI event loop.
    return await asyncio.to_thread(_send_login_code, email, code, valid_minutes, challenge_id)
