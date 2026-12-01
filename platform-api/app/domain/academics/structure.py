"""The academic calendar and the school's class and subject structure."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import AggregateRoot, Entity
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.ids import new_id

_CODE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")


def normalise_code(code: str, field_name: str = "code") -> str:
    value = code.strip().upper().replace(" ", "-")
    if not _CODE.match(value):
        raise ValidationFailed(
            "Codes are 1-32 letters, digits, hyphens or underscores.", details={"field": field_name}
        )
    return value


def _name(value: str, field_name: str = "name", max_len: int = 120) -> str:
    clean = " ".join(value.split())
    if not 1 <= len(clean) <= max_len:
        raise ValidationFailed(
            f"Enter a name of up to {max_len} characters.", details={"field": field_name}
        )
    return clean


#: Most terms a session can hold. Nigerian schools run three; the limit leaves room for other
#: calendars without letting a typo create dozens.
MAX_TERMS = 6
_ORDINALS = ("First", "Second", "Third", "Fourth", "Fifth", "Sixth")


def default_term_name(number: int) -> str:
    """'First Term', 'Second Term', ... for the term's place in its session."""
    return f"{_ORDINALS[number - 1]} Term" if 1 <= number <= MAX_TERMS else f"Term {number}"


@dataclass(kw_only=True, eq=False)
class AcademicSession(AggregateRoot):
    tenant_id: UUID
    name: str
    starts_on: date
    ends_on: date
    is_current: bool = False
    created_at: datetime

    @classmethod
    def create(
        cls, *, tenant_id: UUID, name: str, starts_on: date, ends_on: date, now: datetime
    ) -> AcademicSession:
        if ends_on <= starts_on:
            raise ValidationFailed(
                "The session must end after it starts.", details={"field": "ends_on"}
            )
        if (ends_on - starts_on).days > 450:
            raise ValidationFailed(
                "A session can't be longer than 15 months.", details={"field": "ends_on"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=_name(name, max_len=64),
            starts_on=starts_on,
            ends_on=ends_on,
            created_at=now,
        )


@dataclass(kw_only=True, eq=False)
class Term(Entity):
    """A teaching period of a session. Terms are ordered by their dates; ``number`` is the term's
    place in the session (1 for the first), kept in step whenever a term is added."""

    tenant_id: UUID
    session_id: UUID
    number: int
    name: str
    starts_on: date
    ends_on: date
    is_current: bool = False

    @classmethod
    def create(
        cls,
        *,
        session: AcademicSession,
        name: str | None,
        starts_on: date,
        ends_on: date,
    ) -> Term:
        if ends_on <= starts_on:
            raise ValidationFailed(
                "The term must end after it starts.", details={"field": "ends_on"}
            )
        if starts_on < session.starts_on or ends_on > session.ends_on:
            raise ValidationFailed(
                "The term must fall inside its session's dates.", details={"field": "starts_on"}
            )
        return cls(
            id=new_id(),
            tenant_id=session.tenant_id,
            session_id=session.id,
            number=0,  # placed by number_terms() once the session's terms are known
            name=_name(name, max_len=64) if name else "",
            starts_on=starts_on,
            ends_on=ends_on,
        )


def number_terms(terms: list[Term]) -> list[Term]:
    """Order a session's terms by date and number them 1, 2, 3. Terms without a chosen name get
    the default for their place."""
    ordered = sorted(terms, key=lambda t: t.starts_on)
    if len(ordered) > MAX_TERMS:
        raise ValidationFailed(
            f"A session can have at most {MAX_TERMS} terms.", code="too_many_terms"
        )
    for i, term in enumerate(ordered, start=1):
        if not term.name or term.name == default_term_name(term.number):
            term.name = default_term_name(i)
        term.number = i
    return ordered


@dataclass(kw_only=True, eq=False)
class SchoolClass(Entity):
    tenant_id: UUID
    name: str
    code: str
    grade_level: str
    class_teacher_id: UUID | None = None
    capacity: int | None = None
    active: bool = True
    subject_ids: set[UUID] = field(default_factory=set)

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        name: str,
        code: str,
        grade_level: str,
        capacity: int | None,
        class_teacher_id: UUID | None = None,
    ) -> SchoolClass:
        if capacity is not None and not 1 <= capacity <= 1000:
            raise ValidationFailed(
                "Capacity must be between 1 and 1000.", details={"field": "capacity"}
            )
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=_name(name),
            code=normalise_code(code),
            grade_level=grade_level,
            capacity=capacity,
            class_teacher_id=class_teacher_id,
        )

    def rename(self, name: str) -> None:
        self.name = _name(name)

    def set_capacity(self, capacity: int | None) -> None:
        if capacity is not None and not 1 <= capacity <= 1000:
            raise ValidationFailed(
                "Capacity must be between 1 and 1000.", details={"field": "capacity"}
            )
        self.capacity = capacity

    def has_room(self, current_enrolment: int) -> bool:
        return self.capacity is None or current_enrolment < self.capacity


@dataclass(kw_only=True, eq=False)
class Subject(Entity):
    tenant_id: UUID
    name: str
    code: str
    grade_level: str
    description: str = ""
    #: An elective is taken only by the students who choose it (directly or through a subject
    #: combination). Every student in a class takes the class's core subjects.
    elective: bool = False
    active: bool = True

    @classmethod
    def create(
        cls,
        *,
        tenant_id: UUID,
        name: str,
        code: str,
        grade_level: str,
        description: str = "",
        elective: bool = False,
    ) -> Subject:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            name=_name(name),
            code=normalise_code(code),
            grade_level=grade_level,
            description=description.strip()[:2000],
            elective=elective,
        )

    def update(self, *, name: str | None, description: str | None, elective: bool | None) -> None:
        if name is not None:
            self.name = _name(name)
        if description is not None:
            self.description = description.strip()[:2000]
        if elective is not None:
            self.elective = elective


class EnrolmentStatus(StrEnum):
    ACTIVE = "active"
    WITHDRAWN = "withdrawn"


@dataclass(kw_only=True, eq=False)
class Enrolment(Entity):
    """A student's place in one class for one session.

    A student holds at most one active enrolment per session.
    """

    tenant_id: UUID
    student_id: UUID
    class_id: UUID
    session_id: UUID
    status: EnrolmentStatus = EnrolmentStatus.ACTIVE
    enrolled_at: datetime

    @classmethod
    def create(
        cls, *, tenant_id: UUID, student_id: UUID, class_id: UUID, session_id: UUID, now: datetime
    ) -> Enrolment:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            student_id=student_id,
            class_id=class_id,
            session_id=session_id,
            enrolled_at=now,
        )
