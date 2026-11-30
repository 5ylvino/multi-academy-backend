"""The home screen: one call that returns every card the signed-in person should see.

What appears depends on who they are:

- **family**: a parent sees each linked child; a student sees themselves. Class, today's
  register mark, this term's attendance, fees owed, the latest released report card, today's
  bus trip and any open exeat.
- **teaching**: the classes a teacher teaches, whether today's register is taken, and their
  score sheets still in draft.
- **finance**: for fee staff, this term's billing and collections, payment proofs and online
  payments waiting for review.
- **school**: for leaders, students on roll, today's attendance and staff check-ins, and score
  sheets waiting for approval.

Everything follows the same rules as the screens it summarises: families see only their own
children and only released report cards, and section staff see only their section. Answers
are cached for 30 seconds per person.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.domain.academics.structure import SchoolClass, Term
from app.domain.assessment.gradebook import SheetStatus
from app.domain.attendance.staff import StaffDayStatus
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.operations.hostel import ExeatStatus
from app.domain.operations.transport import BoardingKind, Direction
from app.use_cases.academics.sections import scope_of
from app.use_cases.communication.announcements import reader_of
from app.use_cases.finance.common import load_settings
from app.use_cases.shared.ports import (
    Cache,
    Clock,
    SchoolTime,
    Scope,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

CACHE_SECONDS = 30
# Families hold fees:view for their own children; the school-wide card needs the staff key.
FINANCE_STAFF = "payments:view"
LEADER_VIEW = "dashboards:view_strategic"


@dataclass(frozen=True, slots=True)
class Money:
    minor: int
    currency: str


@dataclass(frozen=True, slots=True)
class ReportCardCard:
    term_id: UUID
    term_name: str
    average: Any
    position: int | None
    out_of: int | None


@dataclass(frozen=True, slots=True)
class ChildCard:
    student_id: UUID
    full_name: str
    class_id: UUID | None
    class_name: str | None
    today: str | None  # present, late, absent, excused, or None (not marked yet)
    term_attendance_rate: float | None
    days_absent: int
    fees_due: Money | None
    latest_report_card: ReportCardCard | None
    bus_today: str | None  # last bus event today: boarded, dropped_off, absent
    away_on_exeat: bool


@dataclass(frozen=True, slots=True)
class ClassCard:
    class_id: UUID
    name: str
    students: int
    register_taken: bool
    is_class_teacher: bool


@dataclass(frozen=True, slots=True)
class TeachingCard:
    classes: list[ClassCard]
    sheets_in_draft: int


@dataclass(frozen=True, slots=True)
class FinanceCard:
    term_name: str | None
    billed: Money
    paid: Money
    outstanding: Money
    collected_today: Money
    overdue_invoices: int
    students_owing: int
    proofs_waiting: int
    online_payments_to_check: int


@dataclass(frozen=True, slots=True)
class SchoolCard:
    students_on_roll: int
    classes: int
    registers_taken: int
    attendance_today: dict[str, int]
    staff_today: dict[str, int]
    sheets_awaiting_approval: int


@dataclass(frozen=True, slots=True)
class Home:
    generated_at: datetime
    today: date
    term_id: UUID | None
    term_name: str | None
    unread_announcements: int
    unread_notifications: int
    family: list[ChildCard] | None = None
    teaching: TeachingCard | None = None
    finance: FinanceCard | None = None
    school: SchoolCard | None = None
    whole_school: bool = True
    section_ids: list[UUID] = field(default_factory=list)


def _key(actor: Principal) -> str:
    return f"portal:home:{actor.school_tenant_id}:{actor.user_id}"


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


class Dashboards:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        cache: Cache,
        clock: Clock,
        school_time: SchoolTime,
    ) -> None:
        self._uow_factory = uow_factory
        self._cache = cache
        self._clock = clock
        self._school_time = school_time

    async def home(self, actor: Principal) -> dict[str, Any]:
        """The person's home screen as JSON-ready data (cached briefly)."""
        actor.require_realm(Realm.SCHOOL)
        cached = await self._cache.get_json(_key(actor))
        if isinstance(cached, dict):
            return cached
        home = await self._build(actor)
        data: dict[str, Any] = _jsonable(asdict(home))
        await self._cache.set_json(_key(actor), data, CACHE_SECONDS)
        return data

    async def _build(self, actor: Principal) -> Home:
        tenant_id = actor.school_tenant_id
        now = self._clock.now()
        today = (await self._school_time.now_local(tenant_id)).date()
        roles = set(actor.roles)
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            term = await uow.academics.current_term()
            reader = await reader_of(uow, actor)
            unread = await uow.communication.unread_announcements(reader, now=now)
            notices = await uow.communication.unread_notifications(actor.user_id)
            classes = {
                c.id: c
                for c in await uow.academics.list_classes(level=None, include_inactive=False)
            }
            scope = await scope_of(uow, actor)
            mine = (
                None
                if scope.whole_school
                else {cid for cid, c in classes.items() if scope.covers(c.school_level)}
            )
            home = Home(
                generated_at=now,
                today=today,
                term_id=term.id if term else None,
                term_name=term.name if term else None,
                unread_announcements=unread,
                unread_notifications=notices,
                whole_school=scope.whole_school,
                section_ids=sorted(scope.section_ids),
            )
            family: list[ChildCard] | None = None
            if SchoolRole.PARENT in roles or SchoolRole.STUDENT in roles:
                family = await self._family(uow, actor, term, classes, today)
            teaching = await self._teaching(uow, actor, term, classes, today)
            finance = (
                await self._finance(uow, tenant_id, term, today, mine)
                if actor.permissions.allows(FINANCE_STAFF)
                else None
            )
            school = (
                await self._school(uow, term, today, mine)
                if actor.permissions.allows(LEADER_VIEW)
                else None
            )
        return Home(
            **{
                **asdict(home),
                "family": family,
                "teaching": teaching,
                "finance": finance,
                "school": school,
            }
        )

    # ---- family ------------------------------------------------------------------------------

    async def _family(
        self,
        uow: UnitOfWork,
        actor: Principal,
        term: Term | None,
        classes: dict[UUID, SchoolClass],
        today: date,
    ) -> list[ChildCard]:
        ids: list[UUID] = []
        if SchoolRole.STUDENT in actor.roles:
            ids.append(actor.user_id)
        if SchoolRole.PARENT in actor.roles:
            ids.extend(link.student_id for link in await uow.guardians.children_of(actor.user_id))
        names = await uow.users.school_names(set(ids))
        currency = (await load_settings(uow, actor.school_tenant_id)).currency
        cards: list[ChildCard] = []
        for student_id in dict.fromkeys(ids):
            class_id = None
            if term is not None:
                class_id = await uow.academics.class_of_student(student_id, term.session_id)
            school_class = classes.get(class_id) if class_id else None
            today_mark = None
            rate = None
            absent = 0
            if term is not None:
                summary = await uow.attendance.student_summary(
                    student_id, term.starts_on, min(today, term.ends_on)
                )
                rate = summary.attendance_rate
                absent = summary.absent
                if class_id is not None:
                    # The plain read: get_mark locks the row for corrections.
                    marks = await uow.attendance.marks_for_class_day(class_id, today)
                    mark = next((m for m in marks if m.student_id == student_id), None)
                    today_mark = mark.status.value if mark else None
            balance = await uow.finance.student_balance(student_id, currency)
            fees = Money(minor=balance.net_due.amount_minor, currency=currency)
            cards_out = await uow.assessment.report_cards_of(student_id)
            latest = cards_out[0] if cards_out else None
            bus = await self._bus_today(uow, student_id, today)
            exeat = await uow.hostel.open_exeat(student_id)
            cards.append(
                ChildCard(
                    student_id=student_id,
                    full_name=names.get(student_id, ""),
                    class_id=class_id,
                    class_name=school_class.name if school_class else None,
                    today=today_mark,
                    term_attendance_rate=rate,
                    days_absent=absent,
                    fees_due=fees,
                    latest_report_card=(
                        ReportCardCard(
                            term_id=latest.term_id,
                            term_name=str(latest.data["term"]["name"]),
                            average=latest.data.get("average"),
                            position=latest.data.get("position"),
                            out_of=latest.data.get("out_of"),
                        )
                        if latest
                        else None
                    ),
                    bus_today=bus,
                    away_on_exeat=exeat is not None and exeat.status is ExeatStatus.OUT,
                )
            )
        return cards

    @staticmethod
    async def _bus_today(uow: UnitOfWork, student_id: UUID, today: date) -> str | None:
        if await uow.transport.assignment(student_id) is None:
            return None
        found: BoardingKind | None = None
        for direction in (Direction.TO_SCHOOL, Direction.FROM_SCHOOL):
            kind = await uow.transport.last_event(student_id, today, direction)
            if kind is not None:
                found = kind
        return found.value if found else None

    # ---- teaching ----------------------------------------------------------------------------

    @staticmethod
    async def _teaching(
        uow: UnitOfWork,
        actor: Principal,
        term: Term | None,
        classes: dict[UUID, SchoolClass],
        today: date,
    ) -> TeachingCard | None:
        taught = await uow.academics.classes_taught_by(actor.user_id)
        led = {cid for cid, c in classes.items() if c.class_teacher_id == actor.user_id}
        mine = sorted((taught | led) & classes.keys(), key=lambda cid: classes[cid].name)
        if not mine:
            return None
        sizes: dict[UUID, int] = {}
        marked: set[UUID] = set()
        drafts = 0
        if term is not None:
            sizes = await uow.portal.class_sizes(term.session_id, set(mine))
            marked = (await uow.portal.day_attendance(today, set(mine))).classes_marked
            subjects = set(await uow.academics.subjects_taught(actor.user_id))
            if subjects:
                for sheet in await uow.assessment.sheets(term_id=term.id, status=SheetStatus.DRAFT):
                    if (sheet.class_id, sheet.subject_id) in subjects:
                        drafts += 1
        return TeachingCard(
            classes=[
                ClassCard(
                    class_id=cid,
                    name=classes[cid].name,
                    students=sizes.get(cid, 0),
                    register_taken=cid in marked,
                    is_class_teacher=cid in led,
                )
                for cid in mine
            ],
            sheets_in_draft=drafts,
        )

    # ---- finance -----------------------------------------------------------------------------

    @staticmethod
    async def _finance(
        uow: UnitOfWork,
        tenant_id: UUID,
        term: Term | None,
        today: date,
        mine: set[UUID] | None,
    ) -> FinanceCard:
        cur = (await load_settings(uow, tenant_id)).currency
        session_id = term.session_id if term else None
        if term is not None:
            totals = await uow.portal.fee_totals(term.id, cur, today, mine)
            billed, paid, outstanding = (
                totals.billed_minor,
                totals.paid_minor,
                totals.outstanding_minor,
            )
            overdue, owing = totals.overdue_invoices, totals.students_owing
        else:
            billed = paid = outstanding = overdue = owing = 0
        return FinanceCard(
            term_name=term.name if term else None,
            billed=Money(billed, cur),
            paid=Money(paid, cur),
            outstanding=Money(outstanding, cur),
            collected_today=Money(
                await uow.portal.collected(today, today, cur, session_id, mine), cur
            ),
            overdue_invoices=overdue,
            students_owing=owing,
            proofs_waiting=await uow.portal.open_proofs(session_id, mine),
            online_payments_to_check=(
                await uow.portal.checkouts_needing_review() if mine is None else 0
            ),
        )

    # ---- school ------------------------------------------------------------------------------

    @staticmethod
    async def _school(
        uow: UnitOfWork, term: Term | None, today: date, mine: set[UUID] | None
    ) -> SchoolCard:
        on_roll = 0
        classes = 0
        attendance: dict[str, int] = {}
        taken = 0
        awaiting = 0
        if term is not None:
            sizes = await uow.portal.class_sizes(term.session_id, mine)
            on_roll = sum(sizes.values())
            classes = len(sizes)
            day = await uow.portal.day_attendance(today, mine)
            attendance = day.by_status
            taken = len(day.classes_marked)
            awaiting = (await uow.portal.sheet_counts(term.id, mine)).get("submitted", 0)
        staff: dict[str, int] = {}
        for check_in in await uow.attendance.check_ins_for_day(today):
            status = check_in.status.value
            staff[status] = staff.get(status, 0) + 1
        staff.setdefault(StaffDayStatus.PRESENT.value, 0)
        return SchoolCard(
            students_on_roll=on_roll,
            classes=classes,
            registers_taken=taken,
            attendance_today=attendance,
            staff_today=staff,
            sheets_awaiting_approval=awaiting,
        )
