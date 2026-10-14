from dataclasses import dataclass
from enum import StrEnum
import ipaddress
import re

import httpx

from app.core.config import settings


class SmsRuError(RuntimeError):
    pass


class CallStatus(StrEnum):
    pending = "pending"
    confirmed = "confirmed"
    expired = "expired"


@dataclass(frozen=True)
class CallCheck:
    check_id: str
    call_phone: str
    call_phone_pretty: str


async def _request(path: str, data: dict[str, str]) -> dict:
    if not settings.sms_ru_api_id:
        raise SmsRuError("SMS.RU API key is not configured")

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{settings.sms_ru_base_url.rstrip('/')}/{path}",
                data={"api_id": settings.sms_ru_api_id, "json": "1", **data},
            )
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SmsRuError("SMS.RU is temporarily unavailable") from exc

    if not isinstance(payload, dict):
        raise SmsRuError("SMS.RU returned an invalid response")
    if payload.get("status") != "OK" or str(payload.get("status_code")) != "100":
        # Do not forward arbitrary provider content or credentials to clients.
        raise SmsRuError("SMS.RU rejected the call check request")
    return payload


async def request_call_check(phone: str, client_ip: str | None) -> CallCheck:
    data = {"phone": phone}
    if client_ip:
        try:
            address = ipaddress.ip_address(client_ip)
            if address.is_global:
                data["ip"] = str(address)
        except ValueError:
            pass

    payload = await _request("callcheck/add", data)
    check_id = payload.get("check_id")
    call_phone = payload.get("call_phone")
    if (
        not isinstance(check_id, str)
        or not check_id.strip()
        or len(check_id) > 80
        or not isinstance(call_phone, str)
        or not re.fullmatch(r"\+?[1-9][0-9]{6,14}", call_phone)
    ):
        raise SmsRuError("SMS.RU returned an invalid call check")
    call_phone = f"+{call_phone.removeprefix('+')}"
    pretty = payload.get("call_phone_pretty")
    return CallCheck(
        check_id=check_id,
        call_phone=call_phone,
        call_phone_pretty=pretty if isinstance(pretty, str) and pretty else call_phone,
    )


async def get_call_status(check_id: str) -> CallStatus:
    payload = await _request("callcheck/status", {"check_id": check_id})
    statuses = {"400": CallStatus.pending, "401": CallStatus.confirmed, "402": CallStatus.expired}
    status = statuses.get(str(payload.get("check_status")))
    if status is None:
        raise SmsRuError("SMS.RU returned an invalid call check status")
    return status
