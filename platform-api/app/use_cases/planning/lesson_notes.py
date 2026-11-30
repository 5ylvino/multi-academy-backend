"""Weekly lesson notes.

Teachers (``lesson_notes:manage``) write notes for the subjects they teach, then submit them.
Leaders with ``curriculum:manage`` in the class's section approve them or send them back with a
comment, and the teacher is told either way. Students and parents (``lesson_notes:read``) read
the approved notes of their class.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.domain.academics.structure import SchoolClass
from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.identity.roles import Realm
from app.domain.planning.lesson_notes import LessonNote, NoteStatus
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.sections import scope_of
from app.use_cases.cbt.common import teaches
from app.use_cases.planning.common import (
    child_class,
    class_of,
    family_classes,
    is_family,
    term_or_current,
)
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

WRITE = "lesson_notes:manage"
READ = "lesson_notes:read"
REVIEW = "curriculum:manage"
MAX_LIST = 200


@dataclass(frozen=True, slots=True)
class NoteInput:
    topic: str
    content: str
    objectives: str | None = None
    resources: str | None = None


@dataclass(frozen=True, slots=True)
class NoteView:
    id: UUID
    class_id: UUID
    subject_id: UUID
    term_id: UUID
    week: int
    topic: str
    objectives: str | None
    content: str
    resources: str | None
    status: str
    author_id: UUID
    author_name: str | None
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    review_comment: str | None
    version: int

    @classmethod
    def of(cls, n: LessonNote, author_name: str | None = None, *, family: bool = False) -> NoteView:
        return cls(
            id=n.id,
            class_id=n.class_id,
            subject_id=n.subject_id,
            term_id=n.term_id,
            week=n.week,
            topic=n.topic,
            objectives=n.objectives,
            content=n.content,
            resources=n.resources,
            status=n.status.value,
            author_id=n.author_id,
            author_name=author_name,
            created_at=n.created_at,
            updated_at=n.updated_at,
            submitted_at=n.submitted_at,
            # Families see the plan, not the staff-room review.
            reviewed_by=None if family else n.reviewed_by,
            reviewed_at=None if family else n.reviewed_at,
            review_comment=None if family else n.review_comment,
            version=n.version,
        )


def _reviewer(actor: Principal) -> bool:
    return actor.permissions.allows(REVIEW)


class LessonNotes:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def create(
        self,
        actor: Principal,
        *,
        class_id: UUID,
        subject_id: UUID,
        term_id: UUID | None,
        week: int,
        data: NoteInput,
    ) -> NoteView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(WRITE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            cls = await class_of(uow, class_id)
            await self._may_write(uow, actor, cls, subject_id)
            term = await term_or_current(uow, term_id)
            if await uow.planning.find_note(cls.id, subject_id, term.id, week) is not None:
                raise Conflict(
                    "There is already a note for this subject, class and week.",
                    code="note_exists",
                )
            note = LessonNote.draft(
                tenant_id=actor.school_tenant_id,
                class_id=cls.id,
                subject_id=subject_id,
                term_id=term.id,
                week=week,
                topic=data.topic,
                objectives=data.objectives,
                content=data.content,
                resources=data.resources,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.planning.add_note(note)
            uow.audit(
                audit.by(
                    actor,
                    "planning.lesson_note_created",
                    target_type="lesson_note",
                    target_id=note.id,
                    class_id=str(cls.id),
                    subject_id=str(subject_id),
                    term_id=str(term.id),
                    week=week,
                )
            )
            await uow.commit()
        return NoteView.of(note)

    async def update(self, actor: Principal, note_id: UUID, data: NoteInput) -> NoteView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(WRITE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            note = await self._own(uow, actor, note_id)
            note.edit(
                topic=data.topic,
                objectives=data.objectives,
                content=data.content,
                resources=data.resources,
                now=self._clock.now(),
            )
            await uow.planning.save_note(note)
            uow.audit(
                audit.by(
                    actor,
                    "planning.lesson_note_updated",
                    target_type="lesson_note",
                    target_id=note.id,
                    version=note.version,
                )
            )
            await uow.commit()
        return NoteView.of(note)

    async def submit(self, actor: Principal, note_id: UUID) -> NoteView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(WRITE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            note = await self._own(uow, actor, note_id)
            note.submit(self._clock.now())
            await uow.planning.save_note(note)
            uow.audit(
                audit.by(
                    actor,
                    "planning.lesson_note_submitted",
                    target_type="lesson_note",
                    target_id=note.id,
                    week=note.week,
                )
            )
            await uow.commit()
        return NoteView.of(note)

    async def review(
        self, actor: Principal, note_id: UUID, *, approve: bool, comment: str | None
    ) -> NoteView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(REVIEW)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            note = await uow.planning.get_note(note_id, for_update=True)
            if note is None:
                raise NotFound("Lesson note not found.")
            cls = await class_of(uow, note.class_id)
            (await scope_of(uow, actor)).require(cls.school_level)
            now = self._clock.now()
            note.review(approve=approve, comment=comment, by=actor.user_id, now=now)
            await uow.planning.save_note(note)
            subject = await uow.academics.get_subject(note.subject_id)
            what = f"{subject.name if subject else 'Lesson'} week {note.week}, {cls.name}"
            await uow.communication.notify(
                [
                    Notification.new(
                        tenant_id=note.tenant_id,
                        user_id=note.author_id,
                        kind=NotificationKind.GENERAL,
                        title=(
                            f"Lesson note approved: {what}"
                            if approve
                            else f"Lesson note returned: {what}"
                        ),
                        body=note.review_comment or "Approved with no comment.",
                        link_type="lesson_note",
                        link_id=note.id,
                        now=now,
                    )
                ]
            )
            uow.audit(
                audit.by(
                    actor,
                    "planning.lesson_note_approved" if approve else "planning.lesson_note_returned",
                    target_type="lesson_note",
                    target_id=note.id,
                    author_id=str(note.author_id),
                    week=note.week,
                )
            )
            await uow.commit()
        return NoteView.of(note)

    async def get(self, actor: Principal, note_id: UUID) -> NoteView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            note = await uow.planning.get_note(note_id)
            if note is None:
                raise NotFound("Lesson note not found.")
            family = is_family(actor)
            await self._may_read(uow, actor, note, family=family)
            names = await uow.users.school_names({note.author_id})
            return NoteView.of(note, names.get(note.author_id), family=family)

    async def list_notes(
        self,
        actor: Principal,
        *,
        term_id: UUID | None,
        class_id: UUID | None,
        subject_id: UUID | None,
        status: NoteStatus | None,
        mine: bool,
        student_id: UUID | None,
        limit: int = MAX_LIST,
    ) -> list[NoteView]:
        """Families: approved notes of their class. Teachers: their own, or (with ``mine`` off)
        notes of classes they teach. Reviewers: every note in their section. Drafts show only to
        their author."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        limit = max(1, min(limit, MAX_LIST))
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            term = await term_or_current(uow, term_id)
            family = is_family(actor)
            author_id: UUID | None = None
            class_ids: set[UUID] | None
            if family:
                own = await child_class(uow, actor, term.session_id, student_id)
                if class_id is not None and class_id != own:
                    raise NotFound("Class not found.")
                class_ids, status = {own}, NoteStatus.APPROVED
            else:
                class_ids = await self._staff_classes(uow, actor, class_id, mine=mine)
                if mine:
                    author_id = actor.user_id
            notes = await uow.planning.notes(
                term_id=term.id,
                class_ids=class_ids,
                subject_id=subject_id,
                author_id=author_id,
                status=status,
                limit=limit,
            )
            # A draft is the teacher's own until they submit it.
            notes = [
                n for n in notes if n.status is not NoteStatus.DRAFT or n.author_id == actor.user_id
            ]
            names = await uow.users.school_names({n.author_id for n in notes})
        return [NoteView.of(n, names.get(n.author_id), family=family) for n in notes]

    # ---- helpers -------------------------------------------------------------------------------

    @staticmethod
    async def _may_write(
        uow: UnitOfWork, actor: Principal, cls: SchoolClass, subject_id: UUID
    ) -> None:
        if subject_id not in cls.subject_ids:
            raise ValidationFailed(
                f"{cls.name} doesn't take this subject.", details={"field": "subject_id"}
            )
        (await scope_of(uow, actor)).require(cls.school_level)
        if not await teaches(uow, actor.user_id, cls, subject_id):
            raise PermissionDenied(
                f"You don't teach this subject in {cls.name}.", code="not_your_subject"
            )

    @staticmethod
    async def _own(uow: UnitOfWork, actor: Principal, note_id: UUID) -> LessonNote:
        note = await uow.planning.get_note(note_id, for_update=True)
        if note is None:
            raise NotFound("Lesson note not found.")
        if note.author_id != actor.user_id:
            raise PermissionDenied("Only the teacher who wrote this note can change it.")
        return note

    @staticmethod
    async def _may_read(
        uow: UnitOfWork, actor: Principal, note: LessonNote, *, family: bool
    ) -> None:
        if family:
            term = await uow.academics.get_term(note.term_id)
            classes = (
                set((await family_classes(uow, actor, term.session_id)).values()) if term else set()
            )
            if note.status is not NoteStatus.APPROVED or note.class_id not in classes:
                raise NotFound("Lesson note not found.")
            return
        if note.author_id == actor.user_id:
            return
        if note.status is NoteStatus.DRAFT:
            raise NotFound("Lesson note not found.")
        cls = await class_of(uow, note.class_id)
        (await scope_of(uow, actor)).require(cls.school_level)
        if _reviewer(actor) or await teaches(uow, actor.user_id, cls, note.subject_id):
            return
        if cls.class_teacher_id == actor.user_id:
            return
        raise PermissionDenied("For the class's teachers and school leaders.")

    @staticmethod
    async def _staff_classes(
        uow: UnitOfWork, actor: Principal, class_id: UUID | None, *, mine: bool
    ) -> set[UUID] | None:
        scope = await scope_of(uow, actor)
        if class_id is not None:
            cls = await class_of(uow, class_id)
            scope.require(cls.school_level)
            if not (mine or _reviewer(actor)) and class_id not in (
                await uow.academics.classes_taught_by(actor.user_id)
            ):
                raise PermissionDenied("For the class's teachers and school leaders.")
            return {class_id}
        if mine:
            return None
        if _reviewer(actor):
            levels = scope.level_filter()
            if levels is None:
                return None
            return {
                c.id
                for c in await uow.academics.list_classes(level=None, include_inactive=True)
                if c.school_level.value in levels
            }
        return await uow.academics.classes_taught_by(actor.user_id)


__all__ = ["LessonNotes", "NoteInput", "NoteView"]
