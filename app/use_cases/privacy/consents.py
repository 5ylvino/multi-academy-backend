"""Guardian consent for optional processing of a child's data (NDPA 2023, section 31).

- A guardian gives or withdraws consent in the app for their own child.
- Staff with ``student_records:update`` (or ``users:update``) record a signed paper form, with a
  note saying where it is kept, and can record a withdrawal the school received.
- Withdrawing can also erase what the processing produced: for the AI tutor, the child's
  conversations. Progress summaries (mastery) are kept unless the school is asked to remove the
  child's record entirely.
- The student, their guardians and staff who can see the student's record can see the history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from app.domain.identity.roles import Realm, SchoolRole
from app.domain.privacy.consent import ConsentMethod, ConsentPurpose, DataConsent, is_child
from app.domain.shared.errors import NotFound, PermissionDenied
from app.use_cases.academics.sections import ensure_student_in_scope
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

RECORD = ("student_records:update", "users:update")
VIEW = ("student_records:view", "users:read", "students:read")
_TARGET = "student"


async def consent_needed(
    uow: UnitOfWork, student_id: UUID, purpose: ConsentPurpose, today: date
) -> bool:
    """True when the student is a child (or of unknown age) with no active guardian consent."""
    profile = await uow.profiles.get(student_id)
    if not is_child(profile.date_of_birth if profile else None, today):
        return False
    return await uow.privacy.active_consent(student_id, purpose) is None


@dataclass(frozen=True, slots=True)
class ConsentView:
    id: UUID
    purpose: str
    method: str
    given_by: UUID
    note: str | None
    given_at: datetime
    withdrawn_at: datetime | None
    withdrawn_by: UUID | None
    active: bool

    @classmethod
    def of(cls, c: DataConsent) -> ConsentView:
        return cls(
            c.id,
            c.purpose.value,
            c.method.value,
            c.given_by,
            c.note,
            c.given_at,
            c.withdrawn_at,
            c.withdrawn_by,
            c.active,
        )


@dataclass(frozen=True, slots=True)
class PurposeStatus:
    purpose: str
    #: False for a student who is 18 or over: they decide for themselves.
    required: bool
    given: bool


@dataclass(frozen=True, slots=True)
class StudentConsentsView:
    student_id: UUID
    purposes: list[PurposeStatus]
    history: list[ConsentView]


@dataclass(frozen=True, slots=True)
class WithdrawalView:
    consent: ConsentView
    erased_sessions: int


class PrivacyConsents:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    @staticmethod
    async def _student(uow: UnitOfWork, student_id: UUID) -> None:
        user = await uow.users.get(student_id)
        if user is None or SchoolRole.STUDENT.value not in user.roles:
            raise NotFound("Student not found.")

    @staticmethod
    async def _acting_as(
        uow: UnitOfWork, actor: Principal, student_id: UUID, *, staff_perms: tuple[str, ...]
    ) -> ConsentMethod:
        """How the actor may act for this student: as a guardian in the app, or as staff
        recording a paper form."""
        if SchoolRole.PARENT.value in actor.roles and await uow.guardians.is_guardian(
            actor.user_id, student_id
        ):
            return ConsentMethod.IN_APP
        if any(actor.permissions.allows(p) for p in staff_perms):
            await ensure_student_in_scope(uow, actor, student_id)
            return ConsentMethod.PAPER
        raise PermissionDenied("Only the student's parent or guardian, or the school, can do this.")

    async def status(self, actor: Principal, student_id: UUID) -> StudentConsentsView:
        actor.require_realm(Realm.SCHOOL)
        today = self._clock.now().date()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await self._student(uow, student_id)
            if actor.user_id != student_id:
                await self._acting_as(uow, actor, student_id, staff_perms=VIEW)
            profile = await uow.profiles.get(student_id)
            child = is_child(profile.date_of_birth if profile else None, today)
            history = await uow.privacy.consents(student_id)
        active = {c.purpose for c in history if c.active}
        return StudentConsentsView(
            student_id=student_id,
            purposes=[
                PurposeStatus(purpose=p.value, required=child, given=p in active)
                for p in ConsentPurpose
            ],
            history=[ConsentView.of(c) for c in history],
        )

    async def give(
        self, actor: Principal, student_id: UUID, *, purpose: ConsentPurpose, note: str | None
    ) -> ConsentView:
        actor.require_realm(Realm.SCHOOL)
        tenant = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            await self._student(uow, student_id)
            method = await self._acting_as(uow, actor, student_id, staff_perms=RECORD)
            consent = DataConsent.give(
                tenant_id=tenant,
                student_id=student_id,
                purpose=purpose,
                method=method,
                given_by=actor.user_id,
                note=note,
                now=self._clock.now(),
            )
            await uow.privacy.add_consent(consent)
            uow.audit(
                audit.by(
                    actor,
                    "privacy.consent_given",
                    target_type=_TARGET,
                    target_id=student_id,
                    purpose=purpose.value,
                    method=method.value,
                )
            )
            await uow.commit()
        return ConsentView.of(consent)

    async def withdraw(
        self, actor: Principal, student_id: UUID, *, purpose: ConsentPurpose, erase: bool
    ) -> WithdrawalView:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await self._student(uow, student_id)
            await self._acting_as(uow, actor, student_id, staff_perms=RECORD)
            consent = await uow.privacy.active_consent(student_id, purpose, for_update=True)
            if consent is None:
                raise NotFound("There is no consent to withdraw.")
            consent.withdraw(by=actor.user_id, now=self._clock.now())
            await uow.privacy.save_consent(consent)
            erased = 0
            if erase and purpose is ConsentPurpose.AI_TUTOR:
                erased = await uow.privacy.delete_tutor_sessions(student_id)
            uow.audit(
                audit.by(
                    actor,
                    "privacy.consent_withdrawn",
                    target_type=_TARGET,
                    target_id=student_id,
                    purpose=purpose.value,
                    erased_sessions=erased,
                )
            )
            await uow.commit()
        return WithdrawalView(consent=ConsentView.of(consent), erased_sessions=erased)


__all__ = ["PrivacyConsents", "consent_needed"]
