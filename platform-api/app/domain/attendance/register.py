"""Daily student registers.

A mark is written once. Changing it later is a correction: it needs a reason, keeps who
changed it and when, and is audited. That keeps the register trustworthy as a legal record.

A school marks the register once a day (morning) or twice (morning and afternoon), as its
settings say. Totals count register sessions, which is how Nigerian report cards state
attendance ("times present" out of "times school opened").
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.shared.entity import Entity
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.ids import new_id

MIN_REASON = 3
MAX_REASON = 500


class AttendanceStatus(StrEnum):
    PRESENT = "present"
    LATE = "late"
    ABSENT = "absent"
    EXCUSED = "excused"  # absent with a reason the school accepts (illness, approved leave)


class RegisterPeriod(StrEnum):
    MORNING = "morning"
    AFTERNOON = "afternoon"


def parse_period(value: str | None) -> RegisterPeriod:
    try:
        return RegisterPeriod(value or RegisterPeriod.MORNING.value)
    except ValueError as exc:
        raise ValidationFailed(
            "The register is morning or afternoon.", details={"field": "period"}
        ) from exc


@dataclass(frozen=True, slots=True)
class RegisterSettings:
    """How a school keeps its student registers."""

    #: 1: a morning register only; 2: morning and afternoon.
    registers_per_day: int = 1
    #: Tell guardians the same day when their child is marked absent (not excused).
    absence_alerts: bool = True
    #: Tell the class teacher when a student has missed this many register sessions in a row;
    #: 0 turns it off.
    alert_after_absences: int = 3
    #: Attendance rate (percent) below which a student is flagged.
    low_attendance_percent: int = 90

    def changed(
        self,
        *,
        registers_per_day: int | None = None,
        absence_alerts: bool | None = None,
        alert_after_absences: int | None = None,
        low_attendance_percent: int | None = None,
    ) -> RegisterSettings:
        new = RegisterSettings(
            registers_per_day=self.registers_per_day
            if registers_per_day is None
            else registers_per_day,
            absence_alerts=self.absence_alerts if absence_alerts is None else absence_alerts,
            alert_after_absences=self.alert_after_absences
            if alert_after_absences is None
            else alert_after_absences,
            low_attendance_percent=self.low_attendance_percent
            if low_attendance_percent is None
            else low_attendance_percent,
        )
        if new.registers_per_day not in (1, 2):
            raise ValidationFailed(
                "Mark the register once or twice a day.", details={"field": "registers_per_day"}
            )
        if not 0 <= new.alert_after_absences <= 30:
            raise ValidationFailed(
                "Pick 0 (off) to 30 sessions.", details={"field": "alert_after_absences"}
            )
        if not 50 <= new.low_attendance_percent <= 100:
            raise ValidationFailed(
                "Pick a percentage from 50 to 100.", details={"field": "low_attendance_percent"}
            )
        return new

    def allows(self, period: RegisterPeriod) -> None:
        if period is RegisterPeriod.AFTERNOON and self.registers_per_day == 1:
            raise ValidationFailed(
                "This school marks a morning register only.",
                details={"field": "period"},
                code="afternoon_register_off",
            )


def absent_run(statuses_latest_first: list[AttendanceStatus]) -> int:
    """How many register sessions in a row, ending with the latest, the student was absent.

    Excused absences break the run: the school already knows why the student is away.
    """
    run = 0
    for status in statuses_latest_first:
        if status is not AttendanceStatus.ABSENT:
            break
        run += 1
    return run


def parse_status(value: str) -> AttendanceStatus:
    try:
        return AttendanceStatus(value)
    except ValueError as exc:
        raise ValidationFailed(
            "Status must be present, late, absent or excused.", details={"field": "status"}
        ) from exc


def ensure_markable_day(day: date, *, today: date, term_start: date, term_end: date) -> None:
    """Registers are for school days in the current term, and never for the future."""
    if day > today:
        raise ValidationFailed("You can't mark a future date.", details={"field": "date"})
    if not term_start <= day <= term_end:
        raise ValidationFailed("That date is outside the current term.", details={"field": "date"})


@dataclass(kw_only=True, eq=False)
class StudentMark(Entity):
    tenant_id: UUID
    class_id: UUID
    session_id: UUID
    student_id: UUID
    day: date
    status: AttendanceStatus
    marked_by: UUID
    marked_at: datetime
    period: RegisterPeriod = RegisterPeriod.MORNING
    note: str | None = None
    corrected_by: UUID | None = None
    corrected_at: datetime | None = None
    correction_reason: str | None = None

    @classmethod
    def record(
        cls,
        *,
        tenant_id: UUID,
        class_id: UUID,
        session_id: UUID,
        student_id: UUID,
        day: date,
        status: AttendanceStatus,
        marked_by: UUID,
        now: datetime,
        note: str | None = None,
        period: RegisterPeriod = RegisterPeriod.MORNING,
    ) -> StudentMark:
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            class_id=class_id,
            session_id=session_id,
            student_id=student_id,
            day=day,
            status=status,
            marked_by=marked_by,
            marked_at=now,
            period=period,
            note=(note or "").strip()[:300] or None,
        )

    def correct(
        self, *, status: AttendanceStatus, reason: str, by: UUID, now: datetime
    ) -> AttendanceStatus:
        """Change the mark; returns the previous status for the audit trail."""
        clean = " ".join(reason.split())
        if not MIN_REASON <= len(clean) <= MAX_REASON:
            raise ValidationFailed("Give a reason for the correction.", details={"field": "reason"})
        if status is self.status:
            raise ValidationFailed(
                "The register already shows that status.", details={"field": "status"}
            )
        previous = self.status
        self.status = status
        self.corrected_by = by
        self.corrected_at = now
        self.correction_reason = clean
        return previous


@dataclass(frozen=True, slots=True)
class AttendanceSummary:
    present: int
    late: int
    absent: int
    excused: int

    @property
    def total(self) -> int:
        return self.present + self.late + self.absent + self.excused

    @property
    def attendance_rate(self) -> float | None:
        """Share of marked days the student was in school (late counts as attended)."""
        if self.total == 0:
            return None
        return round((self.present + self.late) / self.total, 4)
