"""Who may do what with questions and exams.

- Teachers (``cbt:manage``) write questions and draft exams for the subjects they teach.
- School leaders (``cbt:publish``) do that for any subject in their section, and open tests and
  exams to students. A teacher may open their own practice quiz.
- Students (``cbt:take``) sit exams set for their class. Parents (``cbt:read``) see their child's
  results once the school lets them.
"""

from __future__ import annotations

from uuid import UUID

from app.domain.academics.sections import SectionFeature
from app.domain.academics.structure import SchoolClass, Subject
from app.domain.cbt.exams import Exam
from app.domain.shared.errors import NotFound, PermissionDenied
from app.use_cases.academics.sections import require_feature, scope_of
from app.use_cases.shared.ports import UnitOfWork
from app.use_cases.shared.principal import Principal

MANAGE = "cbt:manage"
PUBLISH = "cbt:publish"
READ = "cbt:read"
TAKE = "cbt:take"
RESULTS_ALL = "results:view_all"


def is_leader(actor: Principal) -> bool:
    """Holds ``cbt:publish`` itself. ``cbt:manage`` would imply it under the usual rules, but
    teachers hold ``cbt:manage`` and must not open tests and exams, so the grant is checked as
    given."""
    grants = actor.permissions.grants
    return PUBLISH in grants or "cbt:*" in grants or "*" in grants


async def subject_of(uow: UnitOfWork, subject_id: UUID) -> Subject:
    subject = await uow.academics.get_subject(subject_id)
    if subject is None:
        raise NotFound("Subject not found.")
    return subject


async def teaches(uow: UnitOfWork, user_id: UUID, cls: SchoolClass, subject_id: UUID) -> bool:
    """The subject's teacher in that class, or the class teacher (who covers every subject in
    nursery and primary)."""
    if cls.class_teacher_id == user_id:
        return True
    return await uow.academics.subject_teacher(cls.id, subject_id) == user_id


async def may_write_for(uow: UnitOfWork, actor: Principal, subject: Subject) -> None:
    """Write questions for a subject: leaders in its section, or someone who teaches it."""
    actor.require(MANAGE)
    level = subject.school_level.value
    (await scope_of(uow, actor)).require(level)
    await require_feature(uow, level, SectionFeature.CBT)
    if is_leader(actor):
        return
    for class_id in await uow.academics.classes_taught_by(actor.user_id):
        cls = await uow.academics.get_class(class_id)
        if (
            cls is not None
            and cls.school_level == subject.school_level
            and subject.id in cls.subject_ids
            and await teaches(uow, actor.user_id, cls, subject.id)
        ):
            return
    raise PermissionDenied("You can only do this for subjects you teach.", code="not_your_subject")


async def exam_classes(uow: UnitOfWork, exam: Exam) -> list[SchoolClass]:
    out = []
    for class_id in sorted(exam.class_ids):
        cls = await uow.academics.get_class(class_id)
        if cls is not None:
            out.append(cls)
    return out


async def may_oversee(uow: UnitOfWork, actor: Principal, exam: Exam) -> None:
    """Staff who may see an exam's paper and results: its author, leaders in its section, and
    anyone who teaches it to one of its classes."""
    (await scope_of(uow, actor)).require(exam.school_level)
    if exam.created_by == actor.user_id:
        return
    if is_leader(actor) or actor.permissions.allows(RESULTS_ALL):
        return
    if actor.permissions.allows(MANAGE):
        for cls in await exam_classes(uow, exam):
            if await teaches(uow, actor.user_id, cls, exam.subject_id):
                return
    raise PermissionDenied("For the exam's teachers and school leaders.")


async def may_edit(uow: UnitOfWork, actor: Principal, exam: Exam) -> None:
    """Change a draft: its author, or a leader in its section."""
    actor.require(MANAGE)
    (await scope_of(uow, actor)).require(exam.school_level)
    if exam.created_by != actor.user_id and not is_leader(actor):
        raise PermissionDenied("Only its author or a school leader can change this exam.")
