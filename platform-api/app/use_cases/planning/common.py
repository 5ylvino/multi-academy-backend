"""Shared checks for planning: whose class is whose, and who counts as family."""

from __future__ import annotations

from uuid import UUID

from app.domain.academics.structure import SchoolClass, Term
from app.domain.identity.roles import SchoolRole
from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.sections import FAMILY_ROLES
from app.use_cases.shared.ports import UnitOfWork
from app.use_cases.shared.principal import Principal

#: Roles that can stand in front of a class on the timetable.
TEACHING_ROLES = frozenset(
    {
        SchoolRole.HEAD_TEACHER.value,
        SchoolRole.PRINCIPAL.value,
        SchoolRole.VICE_PRINCIPAL.value,
        SchoolRole.ASSISTANT_HEAD_TEACHER.value,
        SchoolRole.CLASS_TEACHER.value,
        SchoolRole.SUBJECT_TEACHER.value,
    }
)


def is_family(actor: Principal) -> bool:
    """A student or parent, with no staff role beside it."""
    held = frozenset(actor.roles)
    return bool(held & FAMILY_ROLES) and not (held - FAMILY_ROLES)


async def term_or_current(uow: UnitOfWork, term_id: UUID | None) -> Term:
    term = await uow.academics.get_term(term_id) if term_id else await uow.academics.current_term()
    if term is None:
        if term_id:
            raise NotFound("Term not found.")
        raise ValidationFailed("Set the current term first.", code="no_current_term")
    return term


async def class_of(uow: UnitOfWork, class_id: UUID) -> SchoolClass:
    cls = await uow.academics.get_class(class_id)
    if cls is None:
        raise NotFound("Class not found.")
    return cls


async def family_classes(uow: UnitOfWork, actor: Principal, session_id: UUID) -> dict[UUID, UUID]:
    """Each child this person may follow (themself, for a student) with their class."""
    students: set[UUID] = set()
    if SchoolRole.STUDENT.value in actor.roles:
        students.add(actor.user_id)
    if SchoolRole.PARENT.value in actor.roles:
        students |= {link.student_id for link in await uow.guardians.children_of(actor.user_id)}
    out: dict[UUID, UUID] = {}
    for student_id in sorted(students):
        class_id = await uow.academics.class_of_student(student_id, session_id)
        if class_id is not None:
            out[student_id] = class_id
    return out


async def child_class(
    uow: UnitOfWork, actor: Principal, session_id: UUID, student_id: UUID | None
) -> UUID:
    """The class of the student a family member asks about: themself, or a linked child."""
    return (await child_and_class(uow, actor, session_id, student_id))[1]


async def child_and_class(
    uow: UnitOfWork, actor: Principal, session_id: UUID, student_id: UUID | None
) -> tuple[UUID, UUID]:
    """The student a family member asks about (themself, or a linked child) and their class."""
    classes = await family_classes(uow, actor, session_id)
    if student_id is None:
        if SchoolRole.STUDENT.value in actor.roles:
            student_id = actor.user_id
        elif len(classes) == 1:
            student_id = next(iter(classes))
        else:
            raise ValidationFailed("Pick one of your children.", details={"field": "student_id"})
    if student_id not in classes:
        if student_id == actor.user_id or await uow.guardians.is_guardian(
            actor.user_id, student_id
        ):
            raise NotFound("Not in a class this term.", code="no_class")
        raise PermissionDenied("You can only see your own child's class.")
    return student_id, classes[student_id]
