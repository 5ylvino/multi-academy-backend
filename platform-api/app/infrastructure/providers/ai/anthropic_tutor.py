"""The AI tutor on Claude, through the official Anthropic SDK.

- Model ``claude-opus-5-5`` by default, adaptive thinking (always on for this model) with the
  effort from settings.
- Server-side fallback (``fallbacks="default"``): if the model declines for policy reasons the API
  re-runs the request on a fallback model in the same call. If the whole chain declines
  (``stop_reason == "refusal"``) the learner gets a gentle redirect, never an error.
- The system prompt is sent as a cached block: it is stable for a session, so follow-up turns read
  it from the prompt cache.
- SDK errors never leak: everything maps to ``ProviderUnavailable`` (503) with a plain message.
  The SDK already retries 408/409/429/5xx and connection errors twice with backoff.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Literal, cast

import anthropic
import structlog
from anthropic.types.beta import (
    BetaMessage,
    BetaMessageParam,
    BetaOutputConfigParam,
    BetaTextBlockParam,
)

from app.domain.shared.errors import ProviderUnavailable
from app.use_cases.shared.ports import ChatTurn, ModelReply, StructuredReply

_log = structlog.get_logger(__name__)

_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_UNAVAILABLE = "The tutor can't answer right now. Please try again in a minute."
DECLINED_TEXT = (
    "I can't help with that one. Let's get back to your topic: tell me what you'd like to "
    "understand, or ask me for a practice question."
)


def _usage(message: BetaMessage) -> tuple[int, int]:
    u = message.usage
    read = getattr(u, "cache_read_input_tokens", None) or 0
    written = getattr(u, "cache_creation_input_tokens", None) or 0
    return u.input_tokens + read + written, u.output_tokens


def _text(message: BetaMessage) -> str:
    return "".join(b.text for b in message.content if b.type == "text").strip()


class AnthropicTutorModel:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        effort: str,
        timeout_seconds: float,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._model = model
        if effort not in {"low", "medium", "high"}:
            raise ValueError("effort must be low, medium or high")
        self._effort = cast(Literal["low", "medium", "high"], effort)
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout_seconds, max_retries=2
        )

    @property
    def name(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.close()

    def _system(self, system: str) -> list[BetaTextBlockParam]:
        return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

    async def _create(
        self,
        *,
        max_tokens: int,
        system: str,
        messages: list[BetaMessageParam],
        output_config: BetaOutputConfigParam,
    ) -> BetaMessage:
        try:
            message: BetaMessage = await self._client.beta.messages.create(
                model=self._model,
                betas=[_FALLBACK_BETA],
                fallbacks="default",
                thinking={"type": "adaptive"},
                max_tokens=max_tokens,
                system=self._system(system),
                messages=messages,
                output_config=output_config,
            )
            return message
        except anthropic.RateLimitError as exc:
            _log.warning("tutor_model_rate_limited", request_id=_request_id(exc))
            raise ProviderUnavailable(_UNAVAILABLE) from exc
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            _log.error("tutor_model_credentials_rejected", request_id=_request_id(exc))
            raise ProviderUnavailable(_UNAVAILABLE) from exc
        except anthropic.BadRequestError as exc:
            _log.error("tutor_model_bad_request", request_id=_request_id(exc), error=exc.message)
            raise ProviderUnavailable(_UNAVAILABLE) from exc
        except anthropic.APIStatusError as exc:
            _log.warning("tutor_model_error", status=exc.status_code, request_id=_request_id(exc))
            raise ProviderUnavailable(_UNAVAILABLE) from exc
        except anthropic.APIConnectionError as exc:
            _log.warning("tutor_model_unreachable", error=str(exc))
            raise ProviderUnavailable(_UNAVAILABLE) from exc

    async def reply(
        self, *, system: str, conversation: list[ChatTurn], max_tokens: int
    ) -> ModelReply:
        messages = [_message(t) for t in conversation]
        message = await self._create(
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            output_config={"effort": self._effort},
        )
        tokens_in, tokens_out = _usage(message)
        if message.stop_reason == "refusal":
            category = message.stop_details.category if message.stop_details else None
            _log.info("tutor_model_declined", category=category, model=message.model)
            return ModelReply(
                text=DECLINED_TEXT,
                model=message.model,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                declined=True,
            )
        text = _text(message)
        if not text:
            raise ProviderUnavailable(_UNAVAILABLE)
        return ModelReply(
            text=text, model=message.model, input_tokens=tokens_in, output_tokens=tokens_out
        )

    async def structured(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> StructuredReply:
        message = await self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": self._effort,
                "format": {"type": "json_schema", "schema": dict(schema)},
            },
        )
        if message.stop_reason in {"refusal", "max_tokens"}:
            _log.info("tutor_model_structured_stopped", stop_reason=message.stop_reason)
            raise ProviderUnavailable(_UNAVAILABLE)
        try:
            data = json.loads(_text(message))
        except ValueError as exc:
            raise ProviderUnavailable(_UNAVAILABLE) from exc
        if not isinstance(data, dict):
            raise ProviderUnavailable(_UNAVAILABLE)
        tokens_in, tokens_out = _usage(message)
        return StructuredReply(
            data=data, model=message.model, input_tokens=tokens_in, output_tokens=tokens_out
        )


def _message(turn: ChatTurn) -> BetaMessageParam:
    if turn.role == "user":
        return {"role": "user", "content": turn.text}
    return {"role": "assistant", "content": turn.text}


def _request_id(exc: anthropic.APIStatusError) -> str | None:
    return exc.response.headers.get("request-id")


class DisabledTutorModel:
    """No AI provider configured: every call says the tutor isn't available."""

    name = "none"

    async def reply(
        self, *, system: str, conversation: list[ChatTurn], max_tokens: int
    ) -> ModelReply:
        raise ProviderUnavailable("The AI tutor isn't set up for this platform yet.")

    async def structured(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> StructuredReply:
        raise ProviderUnavailable("The AI tutor isn't set up for this platform yet.")
