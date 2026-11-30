"""Questions in the school's bank, and how each kind of answer is marked.

Every kind is marked by the computer, so results are instant and consistent:

- ``single_choice`` and ``true_false``: one right option.
- ``multiple_choice``: every right option and no wrong one (all or nothing).
- ``numeric``: a number, within an optional tolerance.
- ``short_text``: one of the accepted answers, ignoring case, spaces and a final full stop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

LEVELS = frozenset({"nursery", "primary", "secondary"})
MAX_PROMPT = 4000
MAX_OPTION = 500
MAX_OPTIONS = 8
MIN_OPTIONS = 2
MAX_POINTS = Decimal("100")
_OPTION_IDS = "abcdefgh"
_SPACES = re.compile(r"\s+")


class QuestionKind(StrEnum):
    SINGLE_CHOICE = "single_choice"
    MULTIPLE_CHOICE = "multiple_choice"
    TRUE_FALSE = "true_false"
    NUMERIC = "numeric"
    SHORT_TEXT = "short_text"

    @property
    def has_options(self) -> bool:
        return self in {
            QuestionKind.SINGLE_CHOICE,
            QuestionKind.MULTIPLE_CHOICE,
            QuestionKind.TRUE_FALSE,
        }


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class QuestionStatus(StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"


def _text(value: str, limit: int, field_name: str, *, required: bool = True) -> str:
    text = value.strip()
    if required and not text:
        raise ValidationFailed("This can't be empty.", details={"field": field_name})
    if len(text) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field_name})
    return text


def _norm(text: str) -> str:
    return _SPACES.sub(" ", text.strip().casefold()).rstrip(".")


def _decimal(value: str | int | float | Decimal, field_name: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValidationFailed("Enter a number.", details={"field": field_name}) from exc
    if not number.is_finite():
        raise ValidationFailed("Enter a number.", details={"field": field_name})
    return number


@dataclass(frozen=True, slots=True)
class Option:
    id: str
    text: str


@dataclass(frozen=True, slots=True)
class Content:
    """What a question asks and what counts as right. Frozen into an exam when it's published."""

    kind: QuestionKind
    prompt: str
    options: tuple[Option, ...]
    #: Option ids for choice kinds; for ``numeric`` the value then the tolerance; for
    #: ``short_text`` the accepted answers.
    answer: tuple[str, ...]
    explanation: str | None = None

    @classmethod
    def build(
        cls,
        *,
        kind: QuestionKind,
        prompt: str,
        options: list[str] | None,
        correct: list[int] | None,
        value: str | None = None,
        tolerance: str | None = None,
        accepted: list[str] | None = None,
        explanation: str | None = None,
    ) -> Content:
        clean_prompt = _text(prompt, MAX_PROMPT, "prompt")
        note = _text(explanation, 2000, "explanation", required=False) if explanation else None
        if kind is QuestionKind.TRUE_FALSE:
            opts: tuple[Option, ...] = (Option("a", "True"), Option("b", "False"))
            picks = correct or []
            if len(picks) != 1 or picks[0] not in (0, 1):
                raise ValidationFailed(
                    "Say whether it's true or false.", details={"field": "correct"}
                )
            return cls(kind, clean_prompt, opts, (opts[picks[0]].id,), note or None)
        if kind.has_options:
            texts = [_text(o, MAX_OPTION, "options") for o in (options or [])]
            if not MIN_OPTIONS <= len(texts) <= MAX_OPTIONS:
                raise ValidationFailed(
                    f"Give between {MIN_OPTIONS} and {MAX_OPTIONS} options.",
                    details={"field": "options"},
                )
            if len({_norm(t) for t in texts}) != len(texts):
                raise ValidationFailed("Two options are the same.", details={"field": "options"})
            opts = tuple(Option(_OPTION_IDS[i], t) for i, t in enumerate(texts))
            picks = sorted(set(correct or []))
            if any(not 0 <= p < len(opts) for p in picks) or not picks:
                raise ValidationFailed("Mark the right option.", details={"field": "correct"})
            if kind is QuestionKind.SINGLE_CHOICE and len(picks) != 1:
                raise ValidationFailed(
                    "A single-choice question has exactly one right option.",
                    details={"field": "correct"},
                )
            return cls(kind, clean_prompt, opts, tuple(opts[p].id for p in picks), note or None)
        if kind is QuestionKind.NUMERIC:
            if value is None:
                raise ValidationFailed("Give the right number.", details={"field": "value"})
            number = _decimal(value, "value")
            margin = _decimal(tolerance or "0", "tolerance")
            if margin < 0:
                raise ValidationFailed(
                    "Tolerance can't be negative.", details={"field": "tolerance"}
                )
            return cls(kind, clean_prompt, (), (str(number), str(margin)), note or None)
        answers = [_text(a, 200, "accepted") for a in (accepted or [])]
        if not 1 <= len(answers) <= 10:
            raise ValidationFailed(
                "Give between 1 and 10 accepted answers.", details={"field": "accepted"}
            )
        return cls(kind, clean_prompt, (), tuple(dict.fromkeys(answers)), note or None)

    def check_response(self, response: Any) -> Any:
        """The response in its stored shape, or ValidationFailed if it can't be one."""
        if self.kind.has_options:
            ids = response if isinstance(response, list) else None
            known = {o.id for o in self.options}
            if ids is None or not all(isinstance(i, str) and i in known for i in ids):
                raise ValidationFailed("Pick from the options given.", code="invalid_answer")
            picked = sorted(set(ids))
            if self.kind is not QuestionKind.MULTIPLE_CHOICE and len(picked) > 1:
                raise ValidationFailed("Pick one option.", code="invalid_answer")
            return picked
        if not isinstance(response, str) or len(response) > 200:
            raise ValidationFailed("Type a short answer.", code="invalid_answer")
        if self.kind is QuestionKind.NUMERIC and response.strip():
            _decimal(response.strip().replace(",", ""), "answer")
        return response.strip()

    def is_right(self, response: Any) -> bool:
        if response is None or response == [] or response == "":
            return False
        if self.kind.has_options:
            return sorted(response) == sorted(self.answer)
        if self.kind is QuestionKind.NUMERIC:
            try:
                given = Decimal(str(response).replace(",", ""))
            except InvalidOperation:
                return False
            return abs(given - Decimal(self.answer[0])) <= Decimal(self.answer[1])
        return _norm(str(response)) in {_norm(a) for a in self.answer}

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "prompt": self.prompt,
            "options": [{"id": o.id, "text": o.text} for o in self.options],
            "answer": list(self.answer),
            "explanation": self.explanation,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Content:
        return cls(
            kind=QuestionKind(data["kind"]),
            prompt=str(data["prompt"]),
            options=tuple(Option(str(o["id"]), str(o["text"])) for o in data.get("options", [])),
            answer=tuple(str(a) for a in data.get("answer", [])),
            explanation=data.get("explanation"),
        )


def check_points(points: str | int | float | Decimal) -> Decimal:
    value = _decimal(points, "points").quantize(Decimal("0.01"))
    if not Decimal("0") < value <= MAX_POINTS:
        raise ValidationFailed(
            "Points must be more than 0 and at most 100.", details={"field": "points"}
        )
    return value


@dataclass(kw_only=True, eq=False)
class Question(Entity):
    tenant_id: UUID
    subject_id: UUID
    school_level: str
    topic: str | None
    content: Content
    points: Decimal
    difficulty: Difficulty
    status: QuestionStatus
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int = 1

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        subject_id: UUID,
        school_level: str,
        topic: str | None,
        content: Content,
        points: Decimal,
        difficulty: Difficulty,
        by: UUID,
        now: datetime,
    ) -> Question:
        if school_level not in LEVELS:
            raise ValidationFailed(
                "Pick nursery, primary or secondary.", details={"field": "school_level"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            subject_id=subject_id,
            school_level=school_level,
            topic=_text(topic, 120, "topic", required=False) or None if topic else None,
            content=content,
            points=points,
            difficulty=difficulty,
            status=QuestionStatus.ACTIVE,
            created_by=by,
            created_at=now,
            updated_at=now,
        )

    def revise(
        self,
        *,
        topic: str | None,
        content: Content,
        points: Decimal,
        difficulty: Difficulty,
        now: datetime,
    ) -> None:
        """Exams already published keep the version they froze; new exams get this one."""
        if self.status is QuestionStatus.RETIRED:
            raise Conflict("This question is retired.", code="question_retired")
        self.topic = _text(topic, 120, "topic", required=False) or None if topic else None
        self.content = content
        self.points = points
        self.difficulty = difficulty
        self.updated_at = now
        self.version += 1

    def retire(self, now: datetime) -> None:
        self.status = QuestionStatus.RETIRED
        self.updated_at = now
