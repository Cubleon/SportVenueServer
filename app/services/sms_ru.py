import ipaddress

import httpx

from app.core.config import settings


class SmsRuError(RuntimeError):
    pass


def sms_ru_ip(client_ip: str | None) -> str:
    if not client_ip:
        return "-1"
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return "-1"
    return "-1" if address.is_private or address.is_loopback else str(address)


async def request_code_call(phone: str, client_ip: str | None) -> tuple[str, str | None]:
    if not settings.sms_ru_api_id:
        raise SmsRuError("SMS.RU API key is not configured")

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{settings.sms_ru_base_url.rstrip('/')}/code/call",
                data={
                    "api_id": settings.sms_ru_api_id,
                    "phone": phone,
                    "ip": sms_ru_ip(client_ip),
                },
            )
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SmsRuError("SMS.RU is temporarily unavailable") from exc

    code = str(payload.get("code", ""))
    if payload.get("status") != "OK" or len(code) != 4 or not code.isdigit():
        message = str(payload.get("status_text") or "SMS.RU rejected the call request")
        raise SmsRuError(message)
    call_id = payload.get("call_id")
    return code, str(call_id) if call_id is not None else None
