"""External examinations: the bodies, each sitting, students' entries and their results.

Nigerian secondary schools register candidates for public examinations every year: WASSCE
(WAEC), SSCE (NECO), NBC/NTC (NABTEB), UTME (JAMB) and the Junior School BECE. None of this is
hard-coded: a body is a record the school can add to (the five common ones are offered at
first use), and each sitting names its body, year, eligible levels, how results are graded and
how many subjects a candidate takes.

Grading schemes:

- ``nine_point``: A1, B2, B3, C4, C5, C6 (credits), D7, E8 (passes) and F9 (WAEC, NECO, NABTEB).
- ``bece``: A (distinction), C (credit), P (pass) and F (fail).
- ``score_100``: a score from 0 to 100 per subject (JAMB UTME: four subjects, 400 in total).

An entry is one student in one sitting with their subjects (each one a subject the student
takes at school) and, once the body issues it, a candidate number unique within the sitting.
Results are recorded or imported per subject. The school's headline figure, as WAEC reports it,
is how many candidates got five credits including English and Mathematics: each sitting names
the subject codes that must be among the credits and how many credits count.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.ids import new_id

MAX_SUBJECTS = 12
_CODE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,15}$")
_CANDIDATE = re.compile(r"^[A-Z0-9][A-Z0-9/-]{3,23}$")


class Grading(StrEnum):
    NINE_POINT = "nine_point"
    BECE = "bece"
    SCORE_100 = "score_100"


NINE_POINT = ("A1", "B2", "B3", "C4", "C5", "C6", "D7", "E8", "F9")
NINE_POINT_CREDITS = frozenset(NINE_POINT[:6])
BECE_GRADES = ("A", "C", "P", "F")
BECE_CREDITS = frozenset({"A", "C"})
UTME_CREDIT = Decimal("50")

#: Bodies offered when a school first opens external exams: code and name.
DEFAULT_BODIES: tuple[tuple[str, str], ...] = (
    ("WAEC", "West African Examinations Council"),
    ("NECO", "National Examinations Council"),
    ("NABTEB", "National Business and Technical Examinations Board"),
    ("JAMB", "Joint Admissions and Matriculation Board"),
    ("BECE", "Basic Education Certificate Examination (state or federal board)"),
)


def _name(value: str, field: str = "name", max_len: int = 120) -> str:
    clean = " ".join(value.split())
    if not 1 <= len(clean) <= max_len:
        raise ValidationFailed(
            f"Enter a name of up to {max_len} characters.", details={"field": field}
        )
    return clean


def body_code(value: str) -> str:
    code = value.strip().upper()
    if not _CODE.match(code):
        raise ValidationFailed(
            "Codes are up to 16 letters, digits, - or _.", details={"field": "code"}
        )
    return code


def candidate_number(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip().upper()
    if not text:
        return None
    if not _CANDIDATE.match(text):
        raise ValidationFailed(
            "Candidate numbers are 4 to 24 letters, digits, / or -.",
            details={"field": "candidate_number"},
        )
    return text


_clean_candidate = candidate_number


@dataclass(kw_only=True, eq=False)
class ExamBody(Entity):
    tenant_id: UUID
    code: str
    name: str
    active: bool = True

    @classmethod
    def create(cls, *, tenant_id: UUID, code: str, name: str) -> ExamBody:
        return cls(id=new_id(), tenant_id=tenant_id, code=body_code(code), name=_name(name))

    def rename(self, name: str) -> None:
        self.name = _name(name)


class ExamStatus(StrEnum):
    OPEN = "open"  # entries can change
    CLOSED = "closed"  # registration over; results can still be recorded


@dataclass(kw_only=True, eq=False)
class ExternalExam(Entity):
    tenant_id: UUID
    body_id: UUID
    name: str
    year: int
    grading: Grading
    grade_levels: tuple[str, ...]
    min_subjects: int
    max_subjects: int
    #: Subject codes that must be among the credits (e.g. ENG and MTH).
    required_codes: tuple[str, ...]
    credits_needed: int
    register_by: date | None
    status: ExamStatus
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        body_id: UUID,
        name: str,
        year: int,
        grading: Grading,
        grade_levels: Iterable[str],
        min_subjects: int,
        max_subjects: int,
        required_codes: Iterable[str],
        credits_needed: int,
        register_by: date | None,
        now: datetime,
    ) -> ExternalExam:
        exam = cls(
            id=new_id(),
            tenant_id=tenant_id,
            body_id=body_id,
            name=_name(name),
            year=year,
            grading=grading,
            grade_levels=tuple(dict.fromkeys(grade_levels)),
            min_subjects=min_subjects,
            max_subjects=max_subjects,
            required_codes=tuple(dict.fromkeys(body_code(c) for c in required_codes)),
            credits_needed=credits_needed,
            register_by=register_by,
            status=ExamStatus.OPEN,
            created_at=now,
        )
        exam.check()
        return exam

    def check(self) -> None:
        if not 2000 <= self.year <= 2100:
            raise ValidationFailed("Enter the year of the sitting.", details={"field": "year"})
        if not self.grade_levels:
            raise ValidationFailed(
                "Choose the levels that sit this exam.", details={"field": "grade_levels"}
            )
        if not 1 <= self.min_subjects <= self.max_subjects <= MAX_SUBJECTS:
            raise ValidationFailed(
                f"Subjects per candidate run from 1 to {MAX_SUBJECTS}, the least first.",
                details={"field": "max_subjects"},
            )
        if not 0 <= self.credits_needed <= self.max_subjects or len(self.required_codes) > max(
            self.credits_needed, 0
        ):
            raise ValidationFailed(
                "The credits that count can't be more than the subjects taken, and must include "
                "every required subject.",
                details={"field": "credits_needed"},
            )

    def update(
        self,
        *,
        name: str | None = None,
        register_by: date | None = None,
        min_subjects: int | None = None,
        max_subjects: int | None = None,
        required_codes: Iterable[str] | None = None,
        credits_needed: int | None = None,
    ) -> None:
        if name is not None:
            self.name = _name(name)
        if register_by is not None:
            self.register_by = register_by
        if min_subjects is not None:
            self.min_subjects = min_subjects
        if max_subjects is not None:
            self.max_subjects = max_subjects
        if required_codes is not None:
            self.required_codes = tuple(dict.fromkeys(body_code(c) for c in required_codes))
        if credits_needed is not None:
            self.credits_needed = credits_needed
        self.check()

    def ensure_open(self) -> None:
        if self.status is not ExamStatus.OPEN:
            raise Conflict("Registration for this exam is closed.", code="exam_closed")

    def close(self) -> None:
        self.ensure_open()
        self.status = ExamStatus.CLOSED

    def reopen(self) -> None:
        if self.status is ExamStatus.OPEN:
            raise Conflict("Registration is already open.", code="exam_open")
        self.status = ExamStatus.OPEN

    def check_subject_count(self, count: int) -> None:
        if not self.min_subjects <= count <= self.max_subjects:
            raise ValidationFailed(
                f"Candidates take {self.min_subjects} to {self.max_subjects} subjects"
                if self.min_subjects != self.max_subjects
                else f"Candidates take exactly {self.min_subjects} subjects",
                code="subject_count",
                details={"field": "subject_ids"},
            )


class EntryStatus(StrEnum):
    ENTERED = "entered"
    WITHDRAWN = "withdrawn"


@dataclass(kw_only=True, eq=False)
class ExamEntry(Entity):
    tenant_id: UUID
    exam_id: UUID
    student_id: UUID
    subject_ids: tuple[UUID, ...]
    candidate_number: str | None
    status: EntryStatus
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        exam: ExternalExam,
        student_id: UUID,
        subject_ids: Iterable[UUID],
        candidate_number: str | None,
        now: datetime,
    ) -> ExamEntry:
        exam.ensure_open()
        subjects = tuple(dict.fromkeys(subject_ids))
        exam.check_subject_count(len(subjects))
        return cls(
            id=new_id(),
            tenant_id=exam.tenant_id,
            exam_id=exam.id,
            student_id=student_id,
            subject_ids=subjects,
            candidate_number=_clean_candidate(candidate_number),
            status=EntryStatus.ENTERED,
            created_at=now,
        )

    def change_subjects(self, exam: ExternalExam, subject_ids: Iterable[UUID]) -> None:
        exam.ensure_open()
        self._ensure_entered()
        subjects = tuple(dict.fromkeys(subject_ids))
        exam.check_subject_count(len(subjects))
        self.subject_ids = subjects

    def set_candidate_number(self, value: str | None) -> None:
        """Allowed after registration closes: bodies issue numbers late."""
        self._ensure_entered()
        self.candidate_number = _clean_candidate(value)

    def withdraw(self, exam: ExternalExam) -> None:
        exam.ensure_open()
        self._ensure_entered()
        self.status = EntryStatus.WITHDRAWN

    def _ensure_entered(self) -> None:
        if self.status is not EntryStatus.ENTERED:
            raise Conflict("This entry was withdrawn.", code="entry_withdrawn")


@dataclass(frozen=True, slots=True)
class SubjectResult:
    subject_id: UUID
    grade: str  # "B3", "C", or a score such as "67"


def check_result(grading: Grading, value: str) -> str:
    text = value.strip().upper()
    if grading is Grading.NINE_POINT and text in NINE_POINT:
        return text
    if grading is Grading.BECE and text in BECE_GRADES:
        return text
    if grading is Grading.SCORE_100:
        try:
            score = Decimal(text)
        except InvalidOperation:
            score = Decimal(-1)
        if score == score.to_integral_value() and 0 <= score <= 100:
            return str(int(score))
    allowed = {
        Grading.NINE_POINT: "A1 to F9",
        Grading.BECE: "A, C, P or F",
        Grading.SCORE_100: "a whole number from 0 to 100",
    }[grading]
    raise ValidationFailed(f"Enter {allowed}.", code="grade_unknown", details={"field": "grade"})


def is_credit(grading: Grading, grade: str) -> bool:
    if grading is Grading.NINE_POINT:
        return grade in NINE_POINT_CREDITS
    if grading is Grading.BECE:
        return grade in BECE_CREDITS
    return Decimal(grade) >= UTME_CREDIT


def meets_target(
    exam: ExternalExam, results: Iterable[SubjectResult], codes: Mapping[UUID, str]
) -> bool:
    """Enough credits, including every required subject (e.g. five including English and
    Mathematics)."""
    credited = {codes.get(r.subject_id, "") for r in results if is_credit(exam.grading, r.grade)}
    credited.discard("")
    return len(credited) >= exam.credits_needed and set(exam.required_codes) <= credited


def total_score(results: Iterable[SubjectResult]) -> int:
    """A UTME aggregate: the sum of the subject scores."""
    return sum(int(r.grade) for r in results)


__all__ = [
    "BECE_GRADES",
    "DEFAULT_BODIES",
    "NINE_POINT",
    "EntryStatus",
    "ExamBody",
    "ExamEntry",
    "ExamStatus",
    "ExternalExam",
    "Grading",
    "SubjectResult",
    "body_code",
    "candidate_number",
    "check_result",
    "is_credit",
    "meets_target",
    "total_score",
]
