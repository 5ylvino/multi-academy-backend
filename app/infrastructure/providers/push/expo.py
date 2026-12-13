"""Push through Expo's push service (https://docs.expo.dev/push-notifications/sending-notifications/).

Expo relays to Apple (APNs) and Google (FCM) with the credentials kept in the app's EAS project,
so the API holds no Apple or Google keys. An access token is optional; when "enhanced push
security" is on in the Expo project, it is required.

``send`` posts up to 100 messages a request and returns one result per message: a ticket id to
check later, or the reason Expo refused it. ``receipts`` asks for the delivery result of tickets
(up to 1000 a request). ``DeviceNotRegistered`` in either means the app is gone from that phone.
Failures of the service itself raise ``ProviderUnavailable`` so the outbox retries; nothing about
the people is logged.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from app.domain.shared.errors import ProviderUnavailable
from app.use_cases.shared.ports import PushMessage, PushResult

_log = structlog.get_logger(__name__)

BASE_URL = "https://exp.host/--/api/v2/push"
SEND_CHUNK = 100
RECEIPT_CHUNK = 1000
#: The app creates this Android channel ("School notices") before asking to notify.
ANDROID_CHANNEL = "notices"
#: Expo keeps undelivered messages this long (seconds) when a phone is offline.
TTL_SECONDS = 3 * 24 * 3600


def _payload(message: PushMessage) -> dict[str, Any]:
    c = message.content
    data: dict[str, str] = {}
    if c.link_type:
        data["link_type"] = c.link_type
    if c.link_id:
        data["link_id"] = str(c.link_id)
    body: dict[str, Any] = {
        "to": message.to,
        "title": c.title,
        "body": c.body,
        "data": data,
        "sound": "default",
        "priority": "high",
        "channelId": ANDROID_CHANNEL,
        "ttl": TTL_SECONDS,
    }
    if c.urgent:
        body["interruptionLevel"] = "time-sensitive"
    if message.badge is not None:
        body["badge"] = max(0, message.badge)
    return body


def _result(item: Any) -> PushResult:
    if not isinstance(item, dict):
        return PushResult(ticket_id=None, error="unreadable")
    if item.get("status") == "ok":
        ticket = item.get("id")
        return PushResult(ticket_id=str(ticket) if ticket else None)
    details = item.get("details")
    error = str((details.get("error") if isinstance(details, dict) else None) or "error")
    return PushResult(ticket_id=None, device_gone=error == "DeviceNotRegistered", error=error)


class ExpoPushSender:
    def __init__(
        self,
        *,
        access_token: str | None = None,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "masms-platform-api",
        }
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        self._base = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=5.0), headers=headers
        )
        if client is not None:
            self._client.headers.update(headers)

    @property
    def enabled(self) -> bool:
        return True

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, body: Any) -> Any:
        try:
            r = await self._client.post(f"{self._base}/{path}", json=body)
        except httpx.HTTPError as exc:
            _log.warning("push.unreachable", path=path, error=type(exc).__name__)
            raise ProviderUnavailable("The push service could not be reached.") from exc
        if r.status_code != 200:
            _log.warning("push.failed", path=path, status=r.status_code)
            raise ProviderUnavailable("The push service refused the request.")
        try:
            data = r.json().get("data")
        except (ValueError, AttributeError) as exc:
            raise ProviderUnavailable("The push service sent an unreadable reply.") from exc
        return data

    async def send(self, messages: list[PushMessage]) -> list[PushResult]:
        results: list[PushResult] = []
        for start in range(0, len(messages), SEND_CHUNK):
            chunk = messages[start : start + SEND_CHUNK]
            data = await self._post("send", [_payload(m) for m in chunk])
            items = data if isinstance(data, list) and len(data) == len(chunk) else None
            if items is None:
                raise ProviderUnavailable("The push service sent an unexpected reply.")
            results.extend(_result(item) for item in items)
        return results

    async def receipts(self, ticket_ids: list[str]) -> dict[str, PushResult]:
        found: dict[str, PushResult] = {}
        for start in range(0, len(ticket_ids), RECEIPT_CHUNK):
            chunk = ticket_ids[start : start + RECEIPT_CHUNK]
            data = await self._post("getReceipts", {"ids": chunk})
            if not isinstance(data, dict):
                raise ProviderUnavailable("The push service sent an unexpected reply.")
            for ticket_id in chunk:
                if ticket_id in data:
                    result = _result(data[ticket_id])
                    found[ticket_id] = PushResult(
                        ticket_id=ticket_id, device_gone=result.device_gone, error=result.error
                    )
        return found


class NoPushSender:
    """Push not set up: nothing is sent and registrations are kept for when it is."""

    @property
    def enabled(self) -> bool:
        return False

    async def send(self, messages: list[PushMessage]) -> list[PushResult]:
        return [PushResult(ticket_id=None, error="push_disabled") for _ in messages]

    async def receipts(self, ticket_ids: list[str]) -> dict[str, PushResult]:
        return {}
