"""Student registers: who may take them, the daily register, corrections and summaries.

Access: anyone with ``student_attendance:view_all`` covers every class in their sections (the
whole school for whole-school leaders). Everyone else needs a role permission and must teach the
class (homeroom or one of its subjects).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from app.domain.academics.sections import SectionFeature
from app.domain.attendance.register import (
    AttendanceStatus,
    RegisterPeriod,
    RegisterSettings,
    StudentMark,
    absent_run,
    ensure_markable_day,
    parse_period,
    parse_status,
)
from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.sections import require_feature, scope_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    AuditEntry,
    Clock,
    SchoolTime,
    Scope,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

MAX_ENTRIES = 1000
MAX_SUMMARY_DAYS = 400


@dataclass(frozen=True, slots=True)
class RegisterEntry:
    student_id: UUID
    full_name: str
    status: str | None  # None = not marked yet
    marked_at: datetime | None
    corrected: bool
    note: str | None


@dataclass(frozen=True, slots=True)
class RegisterView:
    class_id: UUID
    day: date
    session_id: UUID
    complete: bool
    entries: list[RegisterEntry]
    period: str = RegisterPeriod.MORNING.value


@dataclass(frozen=True, slots=True)
class MarkInput:
    student_id: UUID
    status: str
    note: str | None = None


@dataclass(frozen=True, slots=True)
class SubmitResult:
    recorded: int
    already_marked: list[UUID]


@dataclass(frozen=True, slots=True)
class SummaryView:
    student_id: UUID
    start: date
    end: date
    present: int
    late: int
    absent: int
    excused: int
    attendance_rate: float | None
    below_threshold: bool = False


@dataclass(frozen=True, slots=True)
class RegisterSettingsView:
    registers_per_day: int
    absence_alerts: bool
    alert_after_absences: int
    low_attendance_percent: int

    @classmethod
    def of(cls, s: RegisterSettings) -> RegisterSettingsView:
        return cls(
            s.registers_per_day, s.absence_alerts, s.alert_after_absences, s.low_attendance_percent
        )


async def register_settings(uow: UnitOfWork) -> RegisterSettings:
    return await uow.attendance.register_settings() or RegisterSettings()


_DAY = "%a %d %b"


async def _absence_notices(
    uow: UnitOfWork,
    *,
    settings: RegisterSettings,
    tenant_id: UUID,
    class_teacher: UUID | None,
    class_name: str,
    absent: list[UUID],
    day: date,
    period: RegisterPeriod,
    now: datetime,
) -> list[Notification]:
    """Same-day notices to guardians, and a notice to the class teacher on a run of absences."""
    if not absent:
        return []
    names = await uow.users.school_names(set(absent))
    notices: list[Notification] = []
    when = f"the {period.value} register on {day.strftime(_DAY)}"
    if settings.absence_alerts:
        for student_id in absent:
            first = (names.get(student_id) or "Your child").split()[0]
            for g in await uow.guardians.guardians_of(student_id):
                notices.append(
                    Notification.new(
                        tenant_id=tenant_id,
                        user_id=g.parent_id,
                        kind=NotificationKind.GENERAL,
                        title=f"{first} was marked absent",
                        body=f"{first} was marked absent at {when}. If you know why, please "
                        "tell the class teacher.",
                        link_type="attendance",
                        link_id=student_id,
                        now=now,
                    )
                )
    threshold = settings.alert_after_absences
    if threshold and class_teacher is not None:
        recent = await uow.attendance.recent_statuses(set(absent), upto=day, limit=threshold + 1)
        for student_id in absent:
            # Exactly at the threshold, so the teacher hears once per run, not every session.
            if absent_run(recent.get(student_id, [])) == threshold:
                name = names.get(student_id) or "A student"
                notices.append(
                    Notification.new(
                        tenant_id=tenant_id,
                        user_id=class_teacher,
                        kind=NotificationKind.GENERAL,
                        title=f"{name} has missed {threshold} registers in a row",
                        body=f"{name} ({class_name}) was absent again at {when}.",
                        link_type="attendance",
                        link_id=student_id,
                        now=now,
                    )
                )
    return notices


async def _may_take(uow: UnitOfWork, actor: Principal, class_id: UUID) -> None:
    school_class = await uow.academics.get_class(class_id)
    if school_class is None:
        raise NotFound("Class not found.")
    await require_feature(uow, school_class.grade_level, SectionFeature.ATTENDANCE)
    if await uow.academics.teaches_class(actor.user_id, class_id):
        return
    if actor.permissions.allows("student_attendance:view_all"):
        (await scope_of(uow, actor)).require(school_class.grade_level)
        return
    raise PermissionDenied("You can only take the register for classes you teach.")


class StudentRegisters:
    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, clock: Clock, school_time: SchoolTime
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._school_time = school_time

    async def _today(self, tenant_id: UUID) -> date:
        return (await self._school_time.now_local(tenant_id)).date()

    async def register(
        self, actor: Principal, class_id: UUID, day: date | None, period: str | None = None
    ) -> RegisterView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("student_attendance:read")
        tenant_id = actor.school_tenant_id
        day = day or await self._today(tenant_id)
        which = parse_period(period)
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            (await register_settings(uow)).allows(which)
            school_class = await uow.academics.get_class(class_id)
            if school_class is None:
                raise NotFound("Class not found.")
            await _may_take(uow, actor, class_id)
            term = await uow.academics.current_term()
            if term is None:
                raise ValidationFailed("Set the current term first.", code="no_current_term")
            roster = await uow.academics.roster(class_id, term.session_id)
            marks = {
                m.student_id: m
                for m in await uow.attendance.marks_for_class_day(class_id, day, which)
            }
            people = {
                u.id: u
                for u in await uow.users.school_users_with_roles(
                    tenant_id, frozenset({SchoolRole.STUDENT.value})
                )
            }
        entries = []
        for enrolment in roster:
            mark = marks.get(enrolment.student_id)
            person = people.get(enrolment.student_id)
            entries.append(
                RegisterEntry(
                    student_id=enrolment.student_id,
                    full_name=person.full_name if person else "",
                    status=mark.status.value if mark else None,
                    marked_at=mark.marked_at if mark else None,
                    corrected=bool(mark and mark.corrected_at),
                    note=mark.note if mark else None,
                )
            )
        entries.sort(key=lambda e: (e.full_name.lower(), str(e.student_id)))
        return RegisterView(
            class_id=class_id,
            day=day,
            session_id=term.session_id,
            complete=bool(entries) and all(e.status is not None for e in entries),
            entries=entries,
            period=which.value,
        )

    async def submit(
        self,
        actor: Principal,
        class_id: UUID,
        day: date | None,
        entries: list[MarkInput],
        period: str | None = None,
    ) -> SubmitResult:
        """Record marks. Already-marked students are reported back, never overwritten."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("student_attendance:create")
        if not entries:
            raise ValidationFailed("Mark at least one student.", details={"field": "entries"})
        if len(entries) > MAX_ENTRIES:
            raise ValidationFailed(
                "Too many entries in one register.", details={"field": "entries"}
            )
        ids = [e.student_id for e in entries]
        if len(set(ids)) != len(ids):
            raise ValidationFailed("A student appears twice.", details={"field": "entries"})
        statuses = [parse_status(e.status) for e in entries]
        which = parse_period(period)

        tenant_id = actor.school_tenant_id
        today = await self._today(tenant_id)
        day = day or today
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            school_class = await uow.academics.get_class(class_id)
            if school_class is None or not school_class.active:
                raise NotFound("Class not found.")
            await _may_take(uow, actor, class_id)
            settings = await register_settings(uow)
            settings.allows(which)
            term = await uow.academics.current_term()
            if term is None:
                raise ValidationFailed("Set the current term first.", code="no_current_term")
            ensure_markable_day(day, today=today, term_start=term.starts_on, term_end=term.ends_on)
            enrolled = {e.student_id for e in await uow.academics.roster(class_id, term.session_id)}
            strangers = [str(i) for i in ids if i not in enrolled]
            if strangers:
                raise ValidationFailed(
                    "Some students aren't in this class.", details={"student_ids": strangers}
                )
            marks = [
                StudentMark.record(
                    tenant_id=tenant_id,
                    class_id=class_id,
                    session_id=term.session_id,
                    student_id=entry.student_id,
                    day=day,
                    status=status,
                    marked_by=actor.user_id,
                    now=now,
                    note=entry.note,
                    period=which,
                )
                for entry, status in zip(entries, statuses, strict=True)
            ]
            skipped = await uow.attendance.add_marks(marks)
            await uow.communication.notify(
                await _absence_notices(
                    uow,
                    settings=settings,
                    tenant_id=tenant_id,
                    class_teacher=school_class.class_teacher_id,
                    class_name=school_class.name,
                    absent=[
                        m.student_id
                        for m in marks
                        if m.status is AttendanceStatus.ABSENT and m.student_id not in skipped
                    ],
                    day=day,
                    period=which,
                    now=now,
                )
            )
            counts: dict[str, int] = {}
            for mark in marks:
                if mark.student_id not in skipped:
                    counts[mark.status.value] = counts.get(mark.status.value, 0) + 1
            uow.audit(
                audit.by(
                    actor,
                    "attendance.register_submitted",
                    target_type="class",
                    target_id=class_id,
                    day=day.isoformat(),
                    period=which.value,
                    recorded=len(marks) - len(skipped),
                    already_marked=len(skipped),
                    counts=counts,
                )
            )
            await uow.commit()
        return SubmitResult(recorded=len(marks) - len(skipped), already_marked=skipped)

    async def correct(
        self,
        actor: Principal,
        class_id: UUID,
        *,
        day: date,
        student_id: UUID,
        status: str,
        reason: str,
        period: str | None = None,
    ) -> RegisterEntry:
        actor.require_realm(Realm.SCHOOL)
        actor.require("student_attendance:update")
        new_status = parse_status(status)
        which = parse_period(period)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            await _may_take(uow, actor, class_id)
            mark = await uow.attendance.get_mark(class_id, student_id, day, which)
            if mark is None:
                raise NotFound("That student has no mark for this day yet.")
            previous = mark.correct(
                status=new_status, reason=reason, by=actor.user_id, now=self._clock.now()
            )
            await uow.attendance.save_mark(mark)
            uow.audit(
                AuditEntry(
                    action="attendance.mark_corrected",
                    actor_id=actor.user_id,
                    actor_realm=Realm.SCHOOL,
                    tenant_id=tenant_id,
                    target_type="attendance_mark",
                    target_id=str(mark.id),
                    metadata={
                        "student_id": str(student_id),
                        "day": day.isoformat(),
                        "period": which.value,
                        "from": previous.value,
                        "to": new_status.value,
                        "reason": mark.correction_reason,
                    },
                )
            )
            await uow.commit()
        return RegisterEntry(
            student_id=student_id,
            full_name="",
            status=mark.status.value,
            marked_at=mark.marked_at,
            corrected=True,
            note=mark.note,
        )

    async def summary(
        self, actor: Principal, student_id: UUID, *, start: date | None, end: date | None
    ) -> SummaryView:
        """Defaults to the current term. Students may see their own; parents their children's."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("student_attendance:read")
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            term = await uow.academics.current_term()
            if start is None or end is None:
                if term is None:
                    raise ValidationFailed("Set the current term first.", code="no_current_term")
                start, end = start or term.starts_on, end or term.ends_on
            if end < start or end - start > timedelta(days=MAX_SUMMARY_DAYS):
                raise ValidationFailed(
                    "Pick a range of up to 400 days.", details={"field": "range"}
                )
            is_family = actor.user_id == student_id or await uow.guardians.is_guardian(
                actor.user_id, student_id
            )
            if not is_family:
                class_id = (
                    await uow.academics.class_of_student(student_id, term.session_id)
                    if term
                    else None
                )
                teaches = class_id is not None and await uow.academics.teaches_class(
                    actor.user_id, class_id
                )
                if not teaches:
                    if not actor.permissions.allows("student_attendance:view_all"):
                        raise PermissionDenied("You can only see students you teach.")
                    scope = await scope_of(uow, actor)
                    school_class = await uow.academics.get_class(class_id) if class_id else None
                    if not scope.whole_school and (
                        school_class is None or not scope.covers(school_class.grade_level)
                    ):
                        raise PermissionDenied(
                            "This student is in another section of the school.",
                            code="other_section",
                        )
            totals = await uow.attendance.student_summary(student_id, start, end)
            settings = await register_settings(uow)
        rate = totals.attendance_rate
        return SummaryView(
            student_id=student_id,
            start=start,
            end=end,
            present=totals.present,
            late=totals.late,
            absent=totals.absent,
            excused=totals.excused,
            attendance_rate=rate,
            below_threshold=rate is not None and rate * 100 < settings.low_attendance_percent,
        )

    # ---- settings ------------------------------------------------------------------------

    async def settings(self, actor: Principal) -> RegisterSettingsView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("student_attendance:read")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            return RegisterSettingsView.of(await register_settings(uow))

    async def update_settings(
        self,
        actor: Principal,
        *,
        registers_per_day: int | None,
        absence_alerts: bool | None,
        alert_after_absences: int | None,
        low_attendance_percent: int | None,
    ) -> RegisterSettingsView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("organization_settings:configure")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await register_settings(uow)
            after = before.changed(
                registers_per_day=registers_per_day,
                absence_alerts=absence_alerts,
                alert_after_absences=alert_after_absences,
                low_attendance_percent=low_attendance_percent,
            )
            await uow.attendance.save_register_settings(after)
            uow.audit(
                audit.by(
                    actor,
                    "attendance.register_settings_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    before=vars_of(before),
                    after=vars_of(after),
                )
            )
            await uow.commit()
        return RegisterSettingsView.of(after)


def vars_of(s: RegisterSettings) -> dict[str, object]:
    return {
        "registers_per_day": s.registers_per_day,
        "absence_alerts": s.absence_alerts,
        "alert_after_absences": s.alert_after_absences,
        "low_attendance_percent": s.low_attendance_percent,
    }


__all__ = ["AttendanceStatus", "MarkInput", "StudentRegisters"]
