"""End-of-session promotion: where each student of a class goes next session.

A leader decides, student by student, to promote them to a class, have them repeat, graduate
them or record that they left. Promotion and repeating enrol the student in the next session;
graduating and leaving don't. One decision stands per student per session; making it again
replaces the earlier one and moves (or withdraws) the enrolment it made.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.ids import new_id

MAX_BATCH = 300
_CENT = Decimal("0.01")


class Outcome(StrEnum):
    PROMOTE = "promote"
    REPEAT = "repeat"
    GRADUATE = "graduate"
    LEAVE = "leave"

    @property
    def enrols(self) -> bool:
        return self in (Outcome.PROMOTE, Outcome.REPEAT)


def session_average(term_averages: list[Decimal]) -> Decimal | None:
    """The mean of the term averages released this session, to the cent."""
    if not term_averages:
        return None
    return (sum(term_averages, Decimal(0)) / len(term_averages)).quantize(_CENT, ROUND_HALF_UP)


def suggest(average: Decimal | None, pass_mark: Decimal) -> Outcome | None:
    if average is None:
        return None
    return Outcome.PROMOTE if average >= pass_mark else Outcome.REPEAT


def check_pass_mark(value: Decimal) -> Decimal:
    if not Decimal(0) <= value <= Decimal(100):
        raise ValidationFailed("Use a pass mark from 0 to 100.", details={"field": "pass_mark"})
    return value.quantize(_CENT, ROUND_HALF_UP)


@dataclass(kw_only=True, eq=False)
class Promotion(Entity):
    tenant_id: UUID
    student_id: UUID
    from_session_id: UUID
    from_class_id: UUID
    outcome: Outcome
    to_session_id: UUID
    to_class_id: UUID | None
    enrolment_id: UUID | None
    average: Decimal | None
    note: str | None
    decided_by: UUID
    decided_at: datetime
    version: int = 1

    @classmethod
    def decide(
        cls,
        *,
        tenant_id: UUID,
        student_id: UUID,
        from_session_id: UUID,
        from_class_id: UUID,
        outcome: Outcome,
        to_session_id: UUID,
        to_class_id: UUID | None,
        average: Decimal | None,
        note: str | None,
        by: UUID,
        now: datetime,
    ) -> Promotion:
        record = cls(
            id=new_id(),
            tenant_id=tenant_id,
            student_id=student_id,
            from_session_id=from_session_id,
            from_class_id=from_class_id,
            outcome=outcome,
            to_session_id=to_session_id,
            to_class_id=None,
            enrolment_id=None,
            average=None,
            note=None,
            decided_by=by,
            decided_at=now,
        )
        record._apply(outcome, to_class_id, average, note)
        return record

    def redecide(
        self,
        *,
        outcome: Outcome,
        to_class_id: UUID | None,
        average: Decimal | None,
        note: str | None,
        by: UUID,
        now: datetime,
    ) -> None:
        self._apply(outcome, to_class_id, average, note)
        self.enrolment_id = None
        self.decided_by, self.decided_at = by, now
        self.version += 1

    def _apply(
        self, outcome: Outcome, to_class_id: UUID | None, average: Decimal | None, note: str | None
    ) -> None:
        if outcome.enrols and to_class_id is None:
            raise ValidationFailed(
                "Pick the class for next session.", details={"field": "to_class_id"}
            )
        if not outcome.enrols and to_class_id is not None:
            raise ValidationFailed(
                "Only promoted or repeating students get a class.",
                details={"field": "to_class_id"},
            )
        if outcome is Outcome.REPEAT and to_class_id != self.from_class_id:
            # Classes carry over between sessions, so repeating means the same class again.
            raise ValidationFailed(
                "A repeating student stays in the same class.", details={"field": "to_class_id"}
            )
        if outcome is Outcome.PROMOTE and to_class_id == self.from_class_id:
            raise ValidationFailed(
                "Promote to a different class, or mark the student as repeating.",
                details={"field": "to_class_id"},
            )
        clean = " ".join((note or "").split())
        if len(clean) > 300:
            raise ValidationFailed("Keep the note to 300 characters.", details={"field": "note"})
        self.outcome = outcome
        self.to_class_id = to_class_id
        self.average = average
        self.note = clean or None
