"""Who a tutor session is for, and what the school knows about them.

The tutor is for students, and for parents helping their own child (if the school allows it).
Staff never start sessions; with ``tutor:progress`` they can see the progress of students they
reach (their section, or the classes they teach).

A learner under 18 (or of unknown age) needs a guardian's consent before the tutor sees their
messages (NDPA 2023, section 31); see ``use_cases.privacy.consents``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from app.domain.academics.sections import SectionFeature
from app.domain.identity.roles import SchoolRole
from app.domain.privacy.consent import ConsentPurpose
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.tutoring.limits import TutorSettings
from app.domain.tutoring.topics import grade_of
from app.use_cases.academics.sections import ensure_student_in_scope, require_feature
from app.use_cases.privacy.consents import consent_needed
from app.use_cases.shared.ports import UnitOfWork
from app.use_cases.shared.principal import Principal

USE = "ai:use"
PROGRESS = "tutor:progress"
MANAGE = "tutor:manage"


@dataclass(frozen=True, slots=True)
class Learner:
    id: UUID
    first_name: str
    full_name: str
    grade_level: str
    class_id: UUID
    class_name: str
    grade: str
    #: Subjects of the learner's class: id -> name.
    subjects: dict[UUID, str]


async def learner_for(
    uow: UnitOfWork, actor: Principal, learner_id: UUID | None, settings: TutorSettings
) -> UUID:
    """The learner an actor may tutor: themselves (a student) or their own child (a parent)."""
    actor.require(USE)
    if SchoolRole.STUDENT.value in actor.roles:
        if learner_id not in (None, actor.user_id):
            raise PermissionDenied("You can only use the tutor for yourself.")
        return actor.user_id
    if SchoolRole.PARENT.value in actor.roles:
        if learner_id is None:
            raise ValidationFailed(
                "Choose which child this is for.", details={"field": "learner_id"}
            )
        if not settings.parents_may_use:
            raise PermissionDenied("Your school lets students use the tutor themselves.")
        if not await uow.guardians.is_guardian(actor.user_id, learner_id):
            raise PermissionDenied("You can only use the tutor for your own children.")
        return learner_id
    raise PermissionDenied("The tutor is for students and their parents.")


async def require_consent(uow: UnitOfWork, learner_id: UUID, today: date) -> None:
    if await consent_needed(uow, learner_id, ConsentPurpose.AI_TUTOR, today):
        raise PermissionDenied(
            "A parent or guardian needs to agree before the AI tutor can be used.",
            code="guardian_consent_required",
        )


async def may_view(uow: UnitOfWork, actor: Principal, learner_id: UUID) -> bool:
    """Read access to a learner's sessions and progress."""
    if actor.user_id == learner_id:
        return True
    if SchoolRole.PARENT.value in actor.roles and await uow.guardians.is_guardian(
        actor.user_id, learner_id
    ):
        return True
    if not actor.permissions.allows(PROGRESS):
        return False
    try:
        await ensure_student_in_scope(uow, actor, learner_id)
    except PermissionDenied:
        return False
    return True


async def learner_context(
    uow: UnitOfWork, learner_id: UUID, *, require_tutor: bool = True
) -> Learner:
    """The learner's class, level and subjects. ``require_tutor`` also checks the section has the
    AI tutor on (recommending human tutors doesn't need it)."""
    user = await uow.users.get(learner_id)
    if user is None or SchoolRole.STUDENT.value not in user.roles:
        raise NotFound("Student not found.")
    term = await uow.academics.current_term()
    if term is None:
        raise ValidationFailed("Your school hasn't started this term yet.", code="no_current_term")
    class_id = await uow.academics.class_of_student(learner_id, term.session_id)
    if class_id is None:
        raise Conflict("You haven't been put in a class yet.", code="not_in_class")
    cls = await uow.academics.get_class(class_id)
    if cls is None:
        raise Conflict("You haven't been put in a class yet.", code="not_in_class")
    if require_tutor:
        await require_feature(uow, cls.grade_level, SectionFeature.AI_TUTOR)
    subjects: dict[UUID, str] = {}
    for sid in sorted(cls.subject_ids):
        subject = await uow.academics.get_subject(sid)
        if subject is not None and subject.active:
            subjects[sid] = subject.name
    full = user.full_name.strip()
    level = next(
        (
            g
            for g in await uow.sections.grade_levels(include_inactive=True)
            if g.code == cls.grade_level
        ),
        None,
    )
    return Learner(
        id=learner_id,
        first_name=full.split(" ")[0] if full else "there",
        full_name=full,
        grade_level=cls.grade_level,
        class_id=cls.id,
        class_name=cls.name,
        grade=level.name if level else grade_of(cls.name),
        subjects=subjects,
    )
