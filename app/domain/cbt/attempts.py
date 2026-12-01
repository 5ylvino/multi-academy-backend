"""A student's attempt: the clock, the order they see, their answers and their mark.

The server keeps the time. An attempt ends at the earlier of its duration and the exam's
closing time; answers after that are refused, with a short grace for the network. Questions and
options can be shuffled per student, so neighbours don't see the same paper.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.cbt.exams import Exam, ExamItem
from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, NotFound
from app.domain.shared.ids import new_id

#: Answers sent this long after the deadline still count (a slow network on the last answer).
GRACE = timedelta(seconds=30)
_ZERO = Decimal("0.00")


class AttemptStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"


@dataclass(kw_only=True, eq=False)
class Attempt(Entity):
    tenant_id: UUID
    exam_id: UUID
    student_id: UUID
    attempt_no: int
    status: AttemptStatus
    started_at: datetime
    deadline_at: datetime
    item_order: tuple[UUID, ...]
    #: Per item, the order its options are shown in.
    option_orders: dict[str, list[str]]
    answers: dict[str, Any] = field(default_factory=dict)
    marks: dict[str, str] = field(default_factory=dict)
    score: Decimal | None = None
    max_score: Decimal | None = None
    submitted_at: datetime | None = None
    auto_submitted: bool = False
    version: int = 1

    @classmethod
    def start(
        cls,
        *,
        exam: Exam,
        items: list[ExamItem],
        student_id: UUID,
        attempt_no: int,
        now: datetime,
        seed: int,
    ) -> Attempt:
        rng = random.Random(seed)  # noqa: S311 - shuffling for fairness, not security
        order = [i.id for i in sorted(items, key=lambda i: i.position)]
        if exam.shuffle_questions:
            rng.shuffle(order)
        options: dict[str, list[str]] = {}
        for item in items:
            if item.content is None or not item.content.options:
                continue
            ids = [o.id for o in item.content.options]
            # True/false stays in its natural order.
            if exam.shuffle_options and item.content.kind.value != "true_false":
                rng.shuffle(ids)
            options[str(item.id)] = ids
        deadline = min(now + timedelta(minutes=exam.duration_minutes), exam.closes_at)
        return cls(
            id=new_id(),
            tenant_id=exam.tenant_id,
            exam_id=exam.id,
            student_id=student_id,
            attempt_no=attempt_no,
            status=AttemptStatus.IN_PROGRESS,
            started_at=now,
            deadline_at=deadline,
            item_order=tuple(order),
            option_orders=options,
        )

    def time_left(self, now: datetime) -> int:
        return max(0, int((self.deadline_at - now).total_seconds()))

    def expired(self, now: datetime) -> bool:
        return now > self.deadline_at + GRACE

    def answer(self, item: ExamItem, response: Any, now: datetime) -> None:
        if self.status is not AttemptStatus.IN_PROGRESS:
            raise Conflict("This attempt has been submitted.", code="attempt_submitted")
        if self.expired(now):
            raise Conflict("Time is up.", code="attempt_time_up")
        if item.id not in self.item_order or item.content is None:
            raise NotFound("That question isn't on this paper.")
        clean = item.content.check_response(response)
        if clean in ([], ""):
            self.answers.pop(str(item.id), None)
        else:
            self.answers[str(item.id)] = clean
        self.version += 1

    def submit(self, items: list[ExamItem], now: datetime) -> None:
        if self.status is not AttemptStatus.IN_PROGRESS:
            raise Conflict("This attempt has been submitted.", code="attempt_submitted")
        total = _ZERO
        out_of = _ZERO
        marks: dict[str, str] = {}
        for item in items:
            if item.id not in self.item_order or item.content is None:
                continue
            out_of += item.points
            got = item.points if item.content.is_right(self.answers.get(str(item.id))) else _ZERO
            marks[str(item.id)] = str(got)
            total += got
        self.marks = marks
        self.score, self.max_score = total, out_of
        self.status = AttemptStatus.SUBMITTED
        self.auto_submitted = self.expired(now)
        self.submitted_at = min(now, self.deadline_at + GRACE)
        self.version += 1

    @property
    def percent(self) -> Decimal | None:
        if self.score is None or not self.max_score:
            return None
        return (self.score * 100 / self.max_score).quantize(Decimal("0.01"))
