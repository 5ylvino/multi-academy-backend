"""Results from before a student's time on this platform, kept on their academic record.

A transfer student's results from their previous school, or a school's results from before it
moved here, are entered as historical records. They are shown beside the report cards released
here but never mixed into them: a released card is this school's own computed result, while a
historical record is a copy of what another document says.

Records brought over from the school's previous system also name the term they belong to and,
per line, the subject it is now. When a school moves here in the middle of a session, those
lines count towards the session's cumulative results exactly as an earlier card would; records
typed in by hand (another school's) never do.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import InvalidStateTransition, ValidationFailed
from app.domain.shared.ids import new_id

MAX_SUBJECTS = 30


def _text(value: str | None, field: str, max_len: int, *, required: bool = True) -> str:
    clean = " ".join((value or "").split())
    if (required and not clean) or len(clean) > max_len:
        raise ValidationFailed(f"Enter up to {max_len} characters.", details={"field": field})
    return clean


def _score(value: str | Decimal | None, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValidationFailed("Enter a number.", details={"field": field}) from None
    if not Decimal(0) <= number <= Decimal(100):
        raise ValidationFailed("Scores are between 0 and 100.", details={"field": field})
    return number.quantize(Decimal("0.01"))


@dataclass(frozen=True, slots=True)
class HistoricalLine:
    subject: str
    score: Decimal | None
    grade: str | None
    #: The subject here, for lines brought over from the previous system.
    subject_id: UUID | None = None

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "subject": self.subject,
            "score": None if self.score is None else str(self.score),
            "grade": self.grade,
        }
        if self.subject_id is not None:
            out["subject_id"] = str(self.subject_id)
        return out


@dataclass(kw_only=True, eq=False)
class HistoricalResult(Entity):
    tenant_id: UUID
    student_id: UUID
    school_name: str
    session_label: str
    term_label: str
    level_label: str
    lines: list[HistoricalLine]
    average: Decimal | None
    note: str
    recorded_by: UUID
    recorded_at: datetime
    voided_at: datetime | None = None
    voided_by: UUID | None = None
    void_reason: str | None = None
    #: The term here, for records brought over from the school's previous system.
    term_id: UUID | None = None

    @classmethod
    def record(
        cls,
        *,
        tenant_id: UUID,
        student_id: UUID,
        school_name: str,
        session_label: str,
        term_label: str,
        level_label: str,
        lines: Sequence[tuple[str, str | Decimal | None, str | None]],
        average: str | Decimal | None,
        note: str,
        by: UUID,
        now: datetime,
    ) -> HistoricalResult:
        if len(lines) > MAX_SUBJECTS:
            raise ValidationFailed(
                f"Enter at most {MAX_SUBJECTS} subjects.", details={"field": "subjects"}
            )
        clean = [
            HistoricalLine(
                subject=_text(name, f"subjects[{i}].subject", 120),
                score=_score(score, f"subjects[{i}].score"),
                grade=_text(grade, f"subjects[{i}].grade", 4, required=False).upper() or None,
            )
            for i, (name, score, grade) in enumerate(lines)
        ]
        avg = _score(average, "average")
        if not clean and avg is None:
            raise ValidationFailed(
                "Enter the subjects or the average.", details={"field": "subjects"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            student_id=student_id,
            school_name=_text(school_name, "school_name", 160),
            session_label=_text(session_label, "session_label", 40),
            term_label=_text(term_label, "term_label", 40, required=False),
            level_label=_text(level_label, "level_label", 60),
            lines=clean,
            average=avg,
            note=_text(note, "note", 500, required=False),
            recorded_by=by,
            recorded_at=now,
        )

    @classmethod
    def brought_over(
        cls,
        *,
        tenant_id: UUID,
        student_id: UUID,
        term_id: UUID,
        school_name: str,
        session_label: str,
        term_label: str,
        level_label: str,
        lines: Sequence[tuple[UUID | None, str, str | Decimal | None, str | None]],
        note: str,
        by: UUID,
        now: datetime,
    ) -> HistoricalResult:
        """A term's results from the school's previous system, linked to the term and subjects
        here. The average is worked out from the scores, as a card here would."""
        if not lines:
            raise ValidationFailed("There are no subjects to bring over.")
        record = cls.record(
            tenant_id=tenant_id,
            student_id=student_id,
            school_name=school_name,
            session_label=session_label,
            term_label=term_label,
            level_label=level_label,
            lines=[(name, score, grade) for _, name, score, grade in lines],
            average=None,
            note=note,
            by=by,
            now=now,
        )
        record.term_id = term_id
        record.lines = [
            HistoricalLine(line.subject, line.score, line.grade, subject_id)
            for line, (subject_id, _, _, _) in zip(record.lines, lines, strict=True)
        ]
        scores = [line.score for line in record.lines if line.score is not None]
        if scores:
            record.average = (sum(scores, Decimal(0)) / len(scores)).quantize(Decimal("0.01"))
        return record

    def totals(self) -> dict[UUID, Decimal]:
        """Linked subject scores, for the cumulative average."""
        if self.voided or self.term_id is None:
            return {}
        return {
            line.subject_id: line.score
            for line in self.lines
            if line.subject_id is not None and line.score is not None
        }

    @property
    def voided(self) -> bool:
        return self.voided_at is not None

    def void(self, *, by: UUID, reason: str, now: datetime) -> None:
        if self.voided:
            raise InvalidStateTransition("This record is already voided.", code="already_voided")
        self.void_reason = _text(reason, "reason", 500)
        self.voided_by = by
        self.voided_at = now


__all__ = ["HistoricalLine", "HistoricalResult"]
