"""Results settings, affective and psychomotor ratings, and each student's academic record.

- Leaders with ``grading:manage`` set the results rules and the list of rated traits.
- The class teacher rates their students each term (leaders with ``results:approve`` may too);
  ratings freeze with the report card at release, like comments.
- The academic record lists a student's released report cards and any historical results
  (previous school, earlier system) a leader entered. Families see their own; historical records
  are voided with a reason, never deleted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.domain.academics.structure import SchoolClass, Term
from app.domain.assessment.policy import (
    DEFAULT_TRAITS,
    RATINGS,
    ResultsPolicy,
    Trait,
    TraitDomain,
    check_rating,
    plan_traits,
)
from app.domain.assessment.records import HistoricalResult
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import (
    InvalidStateTransition,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)
from app.use_cases.academics.sections import ensure_student_in_scope
from app.use_cases.assessment.gradebook import in_section
from app.use_cases.identity.guardians import is_guardian_or_self
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "grading:manage"
APPROVE = "results:approve"
VIEW_ALL = "results:view_all"
READ = "results:read"
MAX_RATINGS = 3_000


async def policy_of(uow: UnitOfWork) -> ResultsPolicy:
    return await uow.assessment.policy() or ResultsPolicy()


async def traits_of(uow: UnitOfWork) -> list[Trait]:
    """The school's active traits, or the default list until it saves its own."""
    return await uow.assessment.traits() or list(DEFAULT_TRAITS)


async def card_ratings(
    uow: UnitOfWork, term_id: UUID, student_ids: set[UUID]
) -> dict[UUID, dict[str, list[dict[str, object]]]]:
    """Each student's ratings as frozen on the report card, grouped by domain."""
    traits = await traits_of(uow)
    found = await uow.assessment.ratings(term_id, student_ids)
    out: dict[UUID, dict[str, list[dict[str, object]]]] = {}
    for student_id in student_ids:
        mine = found.get(student_id, {})
        out[student_id] = {
            domain.value: [
                {
                    "trait": t.name,
                    "rating": mine.get(t.code),
                    "label": RATINGS.get(mine.get(t.code, 0)),
                }
                for t in traits
                if t.domain is domain
            ]
            for domain in TraitDomain
        }
    return out


@dataclass(frozen=True, slots=True)
class PolicyView:
    cumulative: bool
    class_positions: bool
    subject_positions: bool
    pass_mark: Decimal

    @classmethod
    def of(cls, p: ResultsPolicy) -> PolicyView:
        return cls(p.cumulative, p.class_positions, p.subject_positions, p.pass_mark)


@dataclass(frozen=True, slots=True)
class TraitView:
    code: str
    name: str
    domain: str


@dataclass(frozen=True, slots=True)
class StudentRatings:
    student_id: UUID
    student_name: str
    ratings: dict[str, int]


@dataclass(frozen=True, slots=True)
class ClassRatings:
    term_id: UUID
    class_id: UUID
    class_name: str
    traits: list[TraitView]
    scale: dict[int, str]
    students: list[StudentRatings]
    can_edit: bool


@dataclass(frozen=True, slots=True)
class RatingEntry:
    student_id: UUID
    trait: str
    rating: int | None


@dataclass(frozen=True, slots=True)
class HistoricalView:
    id: UUID
    school_name: str
    session_label: str
    term_label: str
    level_label: str
    subjects: list[dict[str, object]]
    average: Decimal | None
    note: str
    recorded_at: datetime
    voided: bool
    void_reason: str | None
    #: The term here, for records brought over from the school's previous system.
    term_id: UUID | None

    @classmethod
    def of(cls, r: HistoricalResult) -> HistoricalView:
        return cls(
            id=r.id,
            school_name=r.school_name,
            session_label=r.session_label,
            term_label=r.term_label,
            level_label=r.level_label,
            subjects=[line.as_json() for line in r.lines],
            average=r.average,
            note=r.note,
            recorded_at=r.recorded_at,
            voided=r.voided,
            void_reason=r.void_reason,
            term_id=r.term_id,
        )


@dataclass(frozen=True, slots=True)
class RecordTerm:
    term_id: UUID
    term_name: str
    session_name: str
    class_name: str
    grade_level: str
    average: str | None
    grade: str | None
    position: int | None
    out_of: int
    released_at: datetime


@dataclass(frozen=True, slots=True)
class AcademicRecord:
    student_id: UUID
    student_name: str
    terms: list[RecordTerm]
    historical: list[HistoricalView]


@dataclass(frozen=True, slots=True)
class HistoricalInput:
    school_name: str
    session_label: str
    term_label: str
    level_label: str
    subjects: list[tuple[str, Decimal | None, str | None]]
    average: Decimal | None
    note: str


class Conduct:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- settings -------------------------------------------------------------------------

    async def policy(self, actor: Principal) -> PolicyView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            return PolicyView.of(await policy_of(uow))

    async def set_policy(
        self,
        actor: Principal,
        *,
        cumulative: bool | None,
        class_positions: bool | None,
        subject_positions: bool | None,
        pass_mark: Decimal | None,
    ) -> PolicyView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await policy_of(uow)
            after = before.changed(
                cumulative=cumulative,
                class_positions=class_positions,
                subject_positions=subject_positions,
                pass_mark=pass_mark,
            )
            await uow.assessment.save_policy(after, now=self._clock.now())
            uow.audit(
                audit.by(
                    actor,
                    "assessment.policy_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    before=_policy_fields(before),
                    after=_policy_fields(after),
                )
            )
            await uow.commit()
        return PolicyView.of(after)

    async def traits(self, actor: Principal) -> list[TraitView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            return [_trait(t) for t in await traits_of(uow)]

    async def set_traits(
        self, actor: Principal, traits: list[tuple[str, str, str]]
    ) -> list[TraitView]:
        """Replace the rated traits, in display order. Left-out traits are retired."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        wanted = []
        for i, (code, name, domain) in enumerate(traits):
            try:
                wanted.append((code, name, TraitDomain(domain)))
            except ValueError:
                raise ValidationFailed(
                    "Pick affective or psychomotor.", details={"field": f"traits[{i}].domain"}
                ) from None
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            current = await uow.assessment.traits(include_inactive=True)
            planned = plan_traits(current, wanted)
            await uow.assessment.save_traits(planned)
            active = [t for t in planned if t.active]
            uow.audit(
                audit.by(
                    actor,
                    "assessment.traits_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    traits=[t.code for t in active],
                )
            )
            await uow.commit()
        return [_trait(t) for t in active]

    # ---- ratings --------------------------------------------------------------------------

    async def class_ratings(
        self, actor: Principal, *, term_id: UUID, class_id: UUID
    ) -> ClassRatings:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            term, cls = await self._scope(uow, actor, term_id, class_id)
            if not _may_rate(actor, cls.class_teacher_id) and not actor.permissions.allows(
                VIEW_ALL
            ):
                raise PermissionDenied("For the class teacher and school leaders.")
            return await self._view(uow, actor, term.id, term.session_id, cls)

    async def rate(
        self, actor: Principal, *, term_id: UUID, class_id: UUID, entries: list[RatingEntry]
    ) -> ClassRatings:
        actor.require_realm(Realm.SCHOOL)
        if not entries:
            raise ValidationFailed("Nothing to save.", details={"field": "entries"})
        if len(entries) > MAX_RATINGS:
            raise ValidationFailed(f"Save at most {MAX_RATINGS} ratings at a time.")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            term, cls = await self._scope(uow, actor, term_id, class_id)
            if not _may_rate(actor, cls.class_teacher_id):
                raise PermissionDenied("Only the class teacher or a school leader rates students.")
            release = await uow.assessment.get_release(term.id, cls.id)
            if release is not None and release.visible:
                raise InvalidStateTransition(
                    "These results are released. Withdraw them to change ratings.",
                    code="results_released",
                )
            roster = {e.student_id for e in await uow.academics.roster(cls.id, term.session_id)}
            traits = await traits_of(uow)
            if not await uow.assessment.traits():
                # The school is rating with the defaults: store them so ratings can refer to them.
                await uow.assessment.save_traits(traits)
            codes = {t.code for t in traits}
            clean: dict[tuple[UUID, str], int | None] = {}
            for i, e in enumerate(entries):
                if e.student_id not in roster:
                    raise ValidationFailed(
                        "That student isn't in this class.",
                        details={"field": f"entries[{i}].student_id"},
                        code="not_in_class",
                    )
                if e.trait not in codes:
                    raise ValidationFailed(
                        "Pick one of the school's traits.",
                        details={"field": f"entries[{i}].trait"},
                        code="unknown_trait",
                    )
                clean[(e.student_id, e.trait)] = (
                    None if e.rating is None else check_rating(e.rating, f"entries[{i}].rating")
                )
            await uow.assessment.save_ratings(
                term.id,
                [(who, code, rating) for (who, code), rating in clean.items()],
                by=actor.user_id,
                now=self._clock.now(),
            )
            uow.audit(
                audit.by(
                    actor,
                    "assessment.ratings_saved",
                    target_type="class",
                    target_id=cls.id,
                    term_id=str(term.id),
                    ratings=len(clean),
                )
            )
            view = await self._view(uow, actor, term.id, term.session_id, cls)
            await uow.commit()
        return view

    @staticmethod
    async def _scope(
        uow: UnitOfWork, actor: Principal, term_id: UUID, class_id: UUID
    ) -> tuple[Term, SchoolClass]:
        term = await uow.academics.get_term(term_id)
        if term is None:
            raise NotFound("Term not found.")
        cls = await uow.academics.get_class(class_id)
        if cls is None:
            raise NotFound("Class not found.")
        await in_section(uow, actor, cls)
        return term, cls

    @staticmethod
    async def _view(
        uow: UnitOfWork, actor: Principal, term_id: UUID, session_id: UUID, cls: SchoolClass
    ) -> ClassRatings:
        traits = await traits_of(uow)
        roster = [e.student_id for e in await uow.academics.roster(cls.id, session_id)]
        found = await uow.assessment.ratings(term_id, set(roster))
        names = await uow.users.school_names(set(roster))
        release = await uow.assessment.get_release(term_id, cls.id)
        students = sorted(
            (
                StudentRatings(
                    student_id=s, student_name=names.get(s, ""), ratings=found.get(s, {})
                )
                for s in roster
            ),
            key=lambda s: s.student_name,
        )
        return ClassRatings(
            term_id=term_id,
            class_id=cls.id,
            class_name=cls.name,
            traits=[_trait(t) for t in traits],
            scale=dict(RATINGS),
            students=students,
            can_edit=_may_rate(actor, cls.class_teacher_id)
            and not (release is not None and release.visible),
        )

    # ---- academic record ------------------------------------------------------------------

    async def record(self, actor: Principal, student_id: UUID) -> AcademicRecord:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            name = await self._may_see(uow, actor, student_id)
            cards = await uow.assessment.report_cards_of(student_id)
            historical = await uow.assessment.historical_for(student_id)
        family = actor.user_id == student_id or SchoolRole.PARENT.value in actor.roles
        return AcademicRecord(
            student_id=student_id,
            student_name=name,
            terms=[
                RecordTerm(
                    term_id=c.term_id,
                    term_name=c.data["term"]["name"],
                    session_name=c.data["term"]["session_name"],
                    class_name=c.data["class"]["name"],
                    grade_level=c.data["class"]["grade_level"],
                    average=c.data["average"],
                    grade=c.data.get("grade"),
                    position=c.data["position"],
                    out_of=c.data["out_of"],
                    released_at=c.released_at,
                )
                for c in cards
            ],
            # Families see current records only; staff also see voided ones and why.
            historical=[HistoricalView.of(r) for r in historical if not (family and r.voided)],
        )

    async def add_historical(
        self, actor: Principal, student_id: UUID, data: HistoricalInput
    ) -> HistoricalView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(APPROVE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await self._student(uow, student_id)
            await ensure_student_in_scope(uow, actor, student_id)
            record = HistoricalResult.record(
                tenant_id=actor.school_tenant_id,
                student_id=student_id,
                school_name=data.school_name,
                session_label=data.session_label,
                term_label=data.term_label,
                level_label=data.level_label,
                lines=data.subjects,
                average=data.average,
                note=data.note,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.assessment.add_historical(record)
            uow.audit(
                audit.by(
                    actor,
                    "assessment.historical_result_added",
                    target_type="school_user",
                    target_id=student_id,
                    record_id=str(record.id),
                    school_name=record.school_name,
                    session_label=record.session_label,
                )
            )
            await uow.commit()
        return HistoricalView.of(record)

    async def void_historical(
        self, actor: Principal, student_id: UUID, record_id: UUID, *, reason: str
    ) -> HistoricalView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(APPROVE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            record = await uow.assessment.get_historical(record_id)
            if record is None or record.student_id != student_id:
                raise NotFound("Record not found.")
            await ensure_student_in_scope(uow, actor, student_id)
            record.void(by=actor.user_id, reason=reason, now=self._clock.now())
            await uow.assessment.save_historical(record)
            uow.audit(
                audit.by(
                    actor,
                    "assessment.historical_result_voided",
                    target_type="school_user",
                    target_id=student_id,
                    record_id=str(record.id),
                    reason=record.void_reason,
                )
            )
            await uow.commit()
        return HistoricalView.of(record)

    @staticmethod
    async def _student(uow: UnitOfWork, student_id: UUID) -> str:
        user = await uow.users.get(student_id)
        if user is None or SchoolRole.STUDENT.value not in user.roles:
            raise NotFound("Student not found.")
        return user.full_name

    async def _may_see(self, uow: UnitOfWork, actor: Principal, student_id: UUID) -> str:
        name = await self._student(uow, student_id)
        if await is_guardian_or_self(uow, actor, student_id):
            return name
        if not actor.permissions.allows(VIEW_ALL):
            raise PermissionDenied("For the student, their guardians and school leaders.")
        await ensure_student_in_scope(uow, actor, student_id)
        return name


def _may_rate(actor: Principal, class_teacher: UUID | None) -> bool:
    return class_teacher == actor.user_id or actor.permissions.allows(APPROVE)


def _trait(t: Trait) -> TraitView:
    return TraitView(code=t.code, name=t.name, domain=t.domain.value)


def _policy_fields(p: ResultsPolicy) -> dict[str, object]:
    return {
        "cumulative": p.cumulative,
        "class_positions": p.class_positions,
        "subject_positions": p.subject_positions,
        "pass_mark": str(p.pass_mark),
    }


__all__ = [
    "AcademicRecord",
    "ClassRatings",
    "Conduct",
    "HistoricalInput",
    "HistoricalView",
    "PolicyView",
    "RatingEntry",
    "TraitView",
    "card_ratings",
    "policy_of",
    "traits_of",
]
