"""The school's question bank. Questions are never deleted, only retired, because exams that
students have sat point at them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.domain.cbt.questions import (
    Content,
    Difficulty,
    Question,
    QuestionKind,
    QuestionStatus,
    check_points,
)
from app.domain.identity.roles import Realm
from app.domain.shared.errors import NotFound, PermissionDenied
from app.domain.shared.value_objects import Page
from app.use_cases.academics.sections import scope_of
from app.use_cases.cbt.common import MANAGE, is_leader, may_write_for, subject_of
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal


@dataclass(frozen=True, slots=True)
class QuestionInput:
    kind: QuestionKind
    prompt: str
    options: list[str] | None = None
    correct: list[int] | None = None
    value: str | None = None
    tolerance: str | None = None
    accepted: list[str] | None = None
    explanation: str | None = None
    points: Decimal = Decimal("1")
    difficulty: Difficulty = Difficulty.MEDIUM
    topic: str | None = None

    def content(self) -> Content:
        return Content.build(
            kind=self.kind,
            prompt=self.prompt,
            options=self.options,
            correct=self.correct,
            value=self.value,
            tolerance=self.tolerance,
            accepted=self.accepted,
            explanation=self.explanation,
        )


@dataclass(frozen=True, slots=True)
class QuestionView:
    id: UUID
    subject_id: UUID
    school_level: str
    topic: str | None
    kind: str
    prompt: str
    options: list[dict[str, str]]
    answer: list[str]
    explanation: str | None
    points: Decimal
    difficulty: str
    status: str
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int

    @classmethod
    def of(cls, q: Question) -> QuestionView:
        c: dict[str, Any] = q.content.to_json()
        return cls(
            id=q.id,
            subject_id=q.subject_id,
            school_level=q.school_level,
            topic=q.topic,
            kind=c["kind"],
            prompt=c["prompt"],
            options=c["options"],
            answer=c["answer"],
            explanation=c["explanation"],
            points=q.points,
            difficulty=q.difficulty.value,
            status=q.status.value,
            created_by=q.created_by,
            created_at=q.created_at,
            updated_at=q.updated_at,
            version=q.version,
        )


class QuestionBank:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def create(
        self, actor: Principal, *, subject_id: UUID, question: QuestionInput
    ) -> QuestionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            subject = await subject_of(uow, subject_id)
            await may_write_for(uow, actor, subject)
            q = Question.create(
                tenant_id=actor.school_tenant_id,
                subject_id=subject.id,
                school_level=subject.school_level.value,
                topic=question.topic,
                content=question.content(),
                points=check_points(question.points),
                difficulty=question.difficulty,
                by=actor.user_id,
                now=self._clock.now(),
            )
            await uow.cbt.add_question(q)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.question_created",
                    target_type="cbt_question",
                    target_id=q.id,
                    subject_id=str(subject.id),
                    kind=q.content.kind.value,
                )
            )
            await uow.commit()
        return QuestionView.of(q)

    async def update(
        self, actor: Principal, question_id: UUID, question: QuestionInput
    ) -> QuestionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            q = await self._editable(uow, actor, question_id)
            q.revise(
                topic=question.topic,
                content=question.content(),
                points=check_points(question.points),
                difficulty=question.difficulty,
                now=self._clock.now(),
            )
            await uow.cbt.save_question(q)
            uow.audit(
                audit.by(
                    actor,
                    "cbt.question_updated",
                    target_type="cbt_question",
                    target_id=q.id,
                    version=q.version,
                )
            )
            await uow.commit()
        return QuestionView.of(q)

    async def retire(self, actor: Principal, question_id: UUID) -> QuestionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            q = await self._editable(uow, actor, question_id)
            if q.status is QuestionStatus.RETIRED:
                await uow.rollback()
                return QuestionView.of(q)
            q.retire(self._clock.now())
            await uow.cbt.save_question(q)
            uow.audit(
                audit.by(actor, "cbt.question_retired", target_type="cbt_question", target_id=q.id)
            )
            await uow.commit()
        return QuestionView.of(q)

    async def get(self, actor: Principal, question_id: UUID) -> QuestionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            q = await uow.cbt.get_question(question_id)
            if q is None or not (await scope_of(uow, actor)).covers(q.school_level):
                raise NotFound("Question not found.")
        return QuestionView.of(q)

    async def list_questions(
        self,
        actor: Principal,
        *,
        subject_id: UUID | None,
        topic: str | None,
        difficulty: Difficulty | None,
        status: QuestionStatus | None,
        search: str | None,
        cursor: str | None,
        limit: int,
    ) -> Page[QuestionView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            scope = await scope_of(uow, actor)
            levels = scope.level_filter()
            page = await uow.cbt.list_questions(
                subject_id=subject_id,
                levels=levels,
                topic=topic,
                difficulty=difficulty,
                status=status,
                search=search,
                cursor=cursor,
                limit=max(1, min(limit, 100)),
            )
        return Page(items=[QuestionView.of(q) for q in page.items], next_cursor=page.next_cursor)

    @staticmethod
    async def _editable(uow: UnitOfWork, actor: Principal, question_id: UUID) -> Question:
        q = await uow.cbt.get_question(question_id, for_update=True)
        if q is None or not (await scope_of(uow, actor)).covers(q.school_level):
            raise NotFound("Question not found.")
        if q.created_by != actor.user_id and not is_leader(actor):
            raise PermissionDenied("Only its author or a school leader can change this question.")
        return q
