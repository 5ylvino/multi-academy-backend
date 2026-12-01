"""How much each learner may use the AI tutor in a day, set by the school."""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.shared.errors import RateLimited, ValidationFailed

DEFAULT_DAILY_MESSAGES = 40
MIN_DAILY = 5
MAX_DAILY = 500


@dataclass(frozen=True, slots=True)
class TutorSettings:
    daily_messages: int = DEFAULT_DAILY_MESSAGES
    #: Whether parents may start sessions for their children (always for their own child only).
    parents_may_use: bool = True

    def __post_init__(self) -> None:
        if not MIN_DAILY <= self.daily_messages <= MAX_DAILY:
            raise ValidationFailed(
                f"Allow between {MIN_DAILY} and {MAX_DAILY} messages a day.",
                details={"field": "daily_messages"},
            )


@dataclass(frozen=True, slots=True)
class DailyUsage:
    messages: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


def check_allowance(settings: TutorSettings, used: DailyUsage) -> None:
    if used.messages >= settings.daily_messages:
        raise RateLimited(
            "That's today's tutor time used up. Come back tomorrow, or watch the videos.",
            code="tutor_daily_limit",
            details={"limit": settings.daily_messages},
        )
