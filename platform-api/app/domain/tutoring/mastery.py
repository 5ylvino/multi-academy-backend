"""How well a learner knows a topic, from the practice questions they answer.

The score (0 to 100) moves towards 100 on a right answer and towards 0 on a wrong one, more for
harder questions, so recent work counts most. A topic is "secure" only after enough answers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

#: How far one answer moves the score, by difficulty (1 easy .. 3 hard).
_STEP = {1: 0.2, 2: 0.3, 3: 0.4}
SECURE_SCORE = 75.0
LEARNING_SCORE = 50.0
SECURE_AFTER = 5
WEAK_AFTER = 3


class Level(StrEnum):
    NOT_STARTED = "not_started"
    LEARNING = "learning"
    GETTING_THERE = "getting_there"
    SECURE = "secure"


@dataclass(kw_only=True)
class Mastery:
    tenant_id: UUID
    learner_id: UUID
    subject: str
    topic: str
    attempts: int = 0
    correct: int = 0
    score: float = 0.0
    updated_at: datetime

    def record(self, *, correct: bool, difficulty: int, now: datetime) -> None:
        step = _STEP.get(difficulty, 0.3)
        target = 100.0 if correct else 0.0
        if self.attempts == 0:
            self.score = 60.0 if correct else 20.0
        else:
            self.score = round(self.score + step * (target - self.score), 2)
        self.attempts += 1
        self.correct += int(correct)
        self.updated_at = now

    @property
    def level(self) -> Level:
        if self.attempts == 0:
            return Level.NOT_STARTED
        if self.score >= SECURE_SCORE and self.attempts >= SECURE_AFTER:
            return Level.SECURE
        if self.score >= LEARNING_SCORE:
            return Level.GETTING_THERE
        return Level.LEARNING

    @property
    def weak(self) -> bool:
        return self.attempts >= WEAK_AFTER and self.score < LEARNING_SCORE


def weakest(items: list[Mastery], limit: int = 5) -> list[Mastery]:
    return sorted((m for m in items if m.weak), key=lambda m: (m.score, -m.attempts))[:limit]
