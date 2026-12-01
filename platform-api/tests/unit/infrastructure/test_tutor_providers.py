"""The Claude tutor adapter and YouTube search, against mocked HTTP."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx
import httpx2
import pytest

from app.domain.shared.errors import ProviderUnavailable
from app.infrastructure.providers.ai.anthropic_tutor import (
    DECLINED_TEXT,
    AnthropicTutorModel,
    DisabledTutorModel,
)
from app.infrastructure.providers.video.youtube import (
    NoVideoSearch,
    YouTubeSearch,
    parse_duration,
)
from app.use_cases.shared.ports import ChatTurn


def _message(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "Let's start with halves."}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_read_input_tokens": 300,
            "cache_creation_input_tokens": 0,
        },
    }
    body.update(overrides)
    return body


def _model(handler: Any) -> tuple[AnthropicTutorModel, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        result: httpx2.Response = handler(request)
        return result

    client = anthropic.AsyncAnthropic(
        api_key="sk-ant-test",
        base_url="https://anthropic.test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(record)),
    )
    model = AnthropicTutorModel(
        api_key="unused",
        model="claude-opus-5-5",
        effort="medium",
        timeout_seconds=30,
        client=client,
    )
    return model, seen


async def test_reply_sends_a_cached_system_prompt_with_fallbacks() -> None:
    model, seen = _model(lambda r: httpx2.Response(200, json=_message()))
    reply = await model.reply(
        system="You are a tutor.",
        conversation=[
            ChatTurn("user", "Hi"),
            ChatTurn("assistant", "Hello"),
            ChatTurn("user", "?"),
        ],
        max_tokens=8000,
    )
    assert reply.text == "Let's start with halves."
    assert (reply.input_tokens, reply.output_tokens, reply.declined) == (310, 5, False)
    body = json.loads(seen[0].content)
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert "server-side-fallback-2026-07-01" in seen[0].headers["anthropic-beta"]
    assert model.name == "claude-opus-5-5"


async def test_a_refusal_becomes_a_gentle_redirect() -> None:
    refused = _message(
        content=[],
        stop_reason="refusal",
        stop_details={"type": "refusal", "category": None, "explanation": None},
    )
    model, _ = _model(lambda r: httpx2.Response(200, json=refused))
    reply = await model.reply(system="s", conversation=[ChatTurn("user", "x")], max_tokens=100)
    assert reply.declined
    assert reply.text == DECLINED_TEXT


async def test_structured_output_uses_the_schema() -> None:
    data = {"stem": "2+2?", "choices": ["3", "4"], "answer_index": 1, "explanation": "4"}
    model, seen = _model(
        lambda r: httpx2.Response(
            200, json=_message(content=[{"type": "text", "text": json.dumps(data)}])
        )
    )
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    out = await model.structured(system="s", prompt="p", schema=schema, max_tokens=100)
    assert out.data == data
    sent = json.loads(seen[0].content)["output_config"]
    assert sent["format"] == {"type": "json_schema", "schema": schema}


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(429, json={"type": "error", "error": {"type": "rate_limit_error"}}),
        httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}}),
        httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error"}}),
        httpx2.Response(400, json={"type": "error", "error": {"type": "invalid_request_error"}}),
        httpx2.Response(200, json=_message(content=[{"type": "text", "text": "not json"}])),
    ],
)
async def test_provider_errors_never_leak(response: httpx2.Response) -> None:
    model, _ = _model(lambda r: response)
    with pytest.raises(ProviderUnavailable):
        await model.structured(system="s", prompt="p", schema={"type": "object"}, max_tokens=10)


async def test_unreachable_and_empty_replies() -> None:
    def boom(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    model, _ = _model(boom)
    with pytest.raises(ProviderUnavailable):
        await model.reply(system="s", conversation=[ChatTurn("user", "x")], max_tokens=10)
    empty, _ = _model(lambda r: httpx2.Response(200, json=_message(content=[])))
    with pytest.raises(ProviderUnavailable):
        await empty.reply(system="s", conversation=[ChatTurn("user", "x")], max_tokens=10)
    with pytest.raises(ValueError, match="effort"):
        AnthropicTutorModel(api_key="k", model="m", effort="max", timeout_seconds=5)


async def test_disabled_model() -> None:
    off = DisabledTutorModel()
    with pytest.raises(ProviderUnavailable):
        await off.reply(system="s", conversation=[], max_tokens=1)
    with pytest.raises(ProviderUnavailable):
        await off.structured(system="s", prompt="p", schema={}, max_tokens=1)


def test_iso_durations() -> None:
    assert parse_duration("PT1H2M3S") == 3723
    assert parse_duration("PT45S") == 45
    assert parse_duration("P1D") == 86400
    assert parse_duration("P") is None
    assert parse_duration("nonsense") is None


def _youtube(handler: Any) -> YouTubeSearch:
    return YouTubeSearch(
        api_key="yt-key",
        base_url="https://yt.test/v3",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_youtube_keeps_public_embeddable_lessons_of_a_sensible_length() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/search"):
            items = [
                {"id": {"videoId": v}, "snippet": {"title": f"T {v}", "channelTitle": "Ch"}}
                for v in ("good0000001", "short000002", "private0003", "noembed0004", "good0000001")
            ]
            return httpx.Response(200, json={"items": items})
        detail = {
            "good0000001": ("PT12M", "public", True),
            "short000002": ("PT40S", "public", True),
            "private0003": ("PT10M", "unlisted", True),
            "noembed0004": ("PT10M", "public", False),
        }
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": vid,
                        "contentDetails": {"duration": d},
                        "status": {"privacyStatus": p, "embeddable": e},
                        "statistics": {"viewCount": "1200"},
                    }
                    for vid, (d, p, e) in detail.items()
                ]
            },
        )

    found = await _youtube(handler).search("Fractions Mathematics Primary 3", limit=10)
    assert [(c.video_id, c.duration_seconds, c.view_count) for c in found] == [
        ("good0000001", 720, 1200)
    ]
    params = calls[0].url.params
    assert (params["safeSearch"], params["videoEmbeddable"], params["key"]) == (
        "strict",
        "true",
        "yt-key",
    )
    assert calls[1].url.params["id"] == "good0000001,short000002,private0003,noembed0004"


async def test_youtube_failures_return_nothing() -> None:
    assert await _youtube(lambda r: httpx.Response(403, json={})).search("x", limit=5) == []

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    assert await _youtube(boom).search("x", limit=5) == []
    assert (
        await _youtube(lambda r: httpx.Response(200, json={"items": []})).search("x", limit=5) == []
    )
    assert await NoVideoSearch().search("x", limit=5) == []
