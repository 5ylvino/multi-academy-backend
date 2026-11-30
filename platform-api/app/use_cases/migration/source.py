"""What the importer reads from an old school database, as plain records.

The adapter (``app.infrastructure.legacy``) reads them in one consistent, read-only snapshot.
Text stays as the old system stored it; ``app.domain.migration.mapping`` interprets it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OldUser:
    id: str
    email: str
    name: str
    phone: str | None
    password_hash: str | None
    roles: str | None
    is_active: bool
    archived: bool
    school_level: str | None
    gender: str | None
    admission_no: str | None


@dataclass(frozen=True, slots=True)
class OldSession:
    id: str
    name: str
    start_date: str | None
    end_date: str | None
    is_current: bool


@dataclass(frozen=True, slots=True)
class OldTerm:
    id: str
    session_id: str
    name: str
    code: str | None
    start_date: str | None
    end_date: str | None
    is_current: bool


@dataclass(frozen=True, slots=True)
class OldClass:
    id: str
    name: str
    code: str | None
    school_level: str | None
    class_teacher_id: str | None
    capacity: int | None
    active: bool


@dataclass(frozen=True, slots=True)
class OldSubject:
    id: str
    name: str
    code: str | None
    school_level: str | None
    class_ids: str | None
    active: bool


@dataclass(frozen=True, slots=True)
class OldLink:
    """A pair: (class, teacher), (subject, teacher), (parent, student) or (student, class)."""

    left: str
    right: str
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OldAttendance:
    student_id: str
    class_id: str | None
    date: str
    status: str
    notes: str | None
    marked_by: str | None


class LegacySource(Protocol):
    """One old school database, read in a single consistent snapshot."""

    async def users(self) -> list[OldUser]: ...

    async def sessions(self) -> list[OldSession]: ...

    async def terms(self) -> list[OldTerm]: ...

    async def classes(self) -> list[OldClass]: ...

    async def subjects(self) -> list[OldSubject]: ...

    async def class_teachers(self) -> list[OldLink]: ...

    async def subject_teachers(self) -> list[OldLink]: ...

    async def guardians(self) -> list[OldLink]: ...

    async def enrolments(self) -> list[OldLink]: ...

    def attendance(self, batch: int) -> AsyncIterator[list[OldAttendance]]:
        """Student attendance in batches, oldest first."""
        ...

    async def counts(self) -> dict[str, int]:
        """Row counts of the tables read, for the report."""
        ...
