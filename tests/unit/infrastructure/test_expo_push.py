"""The Expo push adapter against a fake Expo push API."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from app.domain.communication.push import PushContent
from app.domain.shared.errors import ProviderUnavailable
from app.infrastructure.providers.push.expo import ExpoPushSender, NoPushSender
from app.use_cases.shared.ports import PushMessage

BASE = "https://push.test/--/api/v2/push"


def _sender(handler: httpx.MockTransport, token: str | None = None) -> ExpoPushSender:
    return ExpoPushSender(
        access_token=token, base_url=BASE, client=httpx.AsyncClient(transport=handler)
    )


def _message(i: int, *, urgent: bool = False, badge: int | None = 3) -> PushMessage:
    return PushMessage(
        to=f"ExponentPushToken[token{i:010d}]",
        content=PushContent(
            title="Report card ready",
            body="Open the app",
            link_type="report_card",
            link_id=uuid4(),
            urgent=urgent,
        ),
        badge=badge,
    )


async def test_send_chunks_and_reads_each_ticket() -> None:
    bodies: list[list[dict[str, object]]] = []
    headers: list[httpx.Headers] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/send")
        body = json.loads(request.content)
        bodies.append(body)
        headers.append(request.headers)
        data = []
        for m in body:
            if m["to"].endswith("0000000001]"):
                data.append(
                    {
                        "status": "error",
                        "message": "not registered",
                        "details": {"error": "DeviceNotRegistered"},
                    }
                )
            elif m["to"].endswith("0000000002]"):
                data.append(
                    {"status": "error", "message": "too big", "details": {"error": "MessageTooBig"}}
                )
            else:
                data.append({"status": "ok", "id": f"t-{m['to'][-6:-1]}"})
        return httpx.Response(200, json={"data": data})

    sender = _sender(httpx.MockTransport(handle), token="secret-token")
    messages = [_message(i, urgent=i == 0) for i in range(150)]
    results = await sender.send(messages)

    assert [len(b) for b in bodies] == [100, 50]
    assert headers[0]["authorization"] == "Bearer secret-token"
    first = bodies[0][0]
    assert first["channelId"] == "notices"
    assert first["priority"] == "high"
    assert first["interruptionLevel"] == "time-sensitive"
    assert first["badge"] == 3
    assert first["data"] == {
        "link_type": "report_card",
        "link_id": str(messages[0].content.link_id),
    }
    assert "interruptionLevel" not in bodies[0][3]
    assert len(results) == 150
    assert results[1].device_gone
    assert results[1].ticket_id is None
    assert results[2].error == "MessageTooBig"
    assert not results[2].device_gone
    assert results[0].ticket_id == "t-00000"


async def test_receipts_report_gone_devices() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/getReceipts")
        ids = json.loads(request.content)["ids"]
        assert ids == ["a", "b", "c"]
        return httpx.Response(
            200,
            json={
                "data": {
                    "a": {"status": "ok"},
                    "b": {"status": "error", "details": {"error": "DeviceNotRegistered"}},
                }
            },
        )

    receipts = await _sender(httpx.MockTransport(handle)).receipts(["a", "b", "c"])
    assert set(receipts) == {"a", "b"}  # c has no receipt yet
    assert not receipts["a"].device_gone
    assert receipts["b"].device_gone


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, text="down"),
        httpx.Response(429, json={"errors": [{"code": "TOO_MANY_REQUESTS"}]}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"data": [{"status": "ok", "id": "only-one"}]}),
    ],
)
async def test_service_failures_raise_so_the_outbox_retries(response: httpx.Response) -> None:
    sender = _sender(httpx.MockTransport(lambda _: response))
    with pytest.raises(ProviderUnavailable):
        await sender.send([_message(0), _message(1)])


async def test_unreachable_service_raises() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(ProviderUnavailable):
        await _sender(httpx.MockTransport(fail)).receipts(["a"])


async def test_disabled_push_sends_nothing() -> None:
    off = NoPushSender()
    assert not off.enabled
    assert (await off.send([_message(0)]))[0].ticket_id is None
    assert await off.receipts(["a"]) == {}
