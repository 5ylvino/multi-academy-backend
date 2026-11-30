"""Report-card comment drafts for a teacher or head to review.

The model writes a draft per student from the live report card (scores, grades, positions,
attendance and the change since earlier terms). Nothing is saved: the teacher reads each draft,
edits it and saves it through the normal comment route, so every comment a family sees was
chosen by a person.

Only first names and figures go to the model: no surnames, ids or other personal details.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.domain.assessment.results import comment_text
from app.domain.identity.roles import Realm
from app.domain.shared.errors import (
    InvalidStateTransition,
    NotFound,
    PermissionDenied,
    ProviderUnavailable,
    ValidationFailed,
)
from app.use_cases.academics.sections import scope_of
from app.use_cases.assessment.results import APPROVE, Results
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    RateLimiter,
    Scope,
    StructuredReply,
    TutorModel,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

BATCH = 8
PARALLEL = 4
MAX_STUDENTS = 60
DRAFT_TOKENS = 4000
HOURLY_LIMIT = 30


class Which(StrEnum):
    TEACHER = "teacher"
    HEAD = "head"


@dataclass(frozen=True, slots=True)
class DraftView:
    student_id: UUID
    name: str
    current: str | None
    draft: str | None


@dataclass(frozen=True, slots=True)
class DraftsView:
    term_id: UUID
    class_id: UUID
    which: str
    drafts: list[DraftView]


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "comments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "The student's key, e.g. s1."},
                    "comment": {"type": "string", "description": "The draft comment."},
                },
                "required": ["key", "comment"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["comments"],
    "additionalProperties": False,
}


def system_prompt(which: Which, *, level: str, term: str) -> str:
    who = (
        "the class teacher"
        if which is Which.TEACHER
        else "the head of the school section (head teacher or principal)"
    )
    size = (
        "two or three sentences, at most 300 characters"
        if which is Which.TEACHER
        else "one or two sentences, at most 200 characters"
    )
    return f"""You draft end-of-term report card comments for {who} in a Nigerian \
{level} school, for the {term}. A teacher reads every draft and edits it before a family sees it.

Write each comment in British English, in the warm, direct register Nigerian schools use on report \
cards. Base every word on the figures given: name a real strength and the subject or habit that \
most needs work, and end with one concrete next step. Mention attendance only when it is a \
concern. Never invent facts, never compare the student with named classmates, never mention \
positions below the top ten, and never use labels such as "lazy", "weak" or "dull". Refer to the \
student by first name or "they"; don't guess whether the student is a boy or a girl.

Each comment is {size}. Return one comment for every student key you are given."""


def _student(card: Mapping[str, Any]) -> dict[str, Any]:
    name = str(card["student"]["name"]).strip()
    subjects = []
    for line in card.get("subjects", []):
        earlier = [str(v) for v in line.get("earlier_totals", [])]
        subjects.append(
            {
                "subject": line["subject_name"],
                "score": line.get("cumulative") or line["total"],
                "this_term": line["total"],
                "earlier_terms": earlier,
                "grade": line["grade"],
                "remark": line.get("remark"),
                "class_average": line.get("class_average"),
            }
        )
    position = card.get("position")
    out_of = card.get("out_of")
    return {
        "first_name": name.split(" ")[0] if name else "The student",
        "average": card.get("average"),
        "overall_grade": card.get("grade"),
        "position": position if isinstance(position, int) and position <= 10 else None,
        "class_size": out_of,
        "class_average": card.get("class_average"),
        "attendance": card.get("attendance"),
        "subjects": subjects,
    }


class CommentDrafts:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        results: Results,
        model: TutorModel,
        limiter: RateLimiter,
    ) -> None:
        self._uow_factory = uow_factory
        self._results = results
        self._model = model
        self._limiter = limiter

    async def _check(
        self, actor: Principal, *, term_id: UUID, class_id: UUID, which: Which
    ) -> None:
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            cls = await uow.academics.get_class(class_id)
            if cls is None:
                raise NotFound("Class not found.")
            if which is Which.TEACHER and cls.class_teacher_id != actor.user_id:
                raise PermissionDenied("Only the class teacher writes this comment.")
            if which is Which.HEAD:
                actor.require(APPROVE)
                (await scope_of(uow, actor)).require(cls.school_level)
            release = await uow.assessment.get_release(term_id, class_id)
            if release is not None and release.visible:
                raise InvalidStateTransition(
                    "These results are released. Withdraw them to change comments.",
                    code="results_released",
                )

    async def draft(
        self,
        actor: Principal,
        *,
        term_id: UUID,
        class_id: UUID,
        which: Which,
        student_ids: Sequence[UUID] | None,
    ) -> DraftsView:
        actor.require_realm(Realm.SCHOOL)
        await self._check(actor, term_id=term_id, class_id=class_id, which=which)
        await self._limiter.hit(
            f"comment_drafts:user:{actor.user_id}", limit=HOURLY_LIMIT, window_seconds=3600
        )
        sheet = await self._results.broadsheet(actor, term_id=term_id, class_id=class_id)
        wanted = {str(s) for s in student_ids} if student_ids else None
        cards = [
            c
            for c in sheet.cards
            if (wanted is None or c["student"]["id"] in wanted) and c.get("subjects")
        ]
        if not cards:
            raise ValidationFailed("There are no marks to comment on yet.", code="no_marks")
        if len(cards) > MAX_STUDENTS:
            raise ValidationFailed(
                f"Draft for up to {MAX_STUDENTS} students at a time.",
                details={"field": "student_ids"},
            )
        first = cards[0]
        system = system_prompt(
            which, level=first["class"]["school_level"], term=first["term"]["name"]
        )
        keyed = {f"s{i}": card for i, card in enumerate(cards, start=1)}
        keys = list(keyed)
        batches = [keys[i : i + BATCH] for i in range(0, len(keys), BATCH)]
        gate = asyncio.Semaphore(PARALLEL)

        async def run(batch: list[str]) -> StructuredReply:
            payload = {k: _student(keyed[k]) for k in batch}
            prompt = (
                "Draft a comment for each student below. Figures are out of 100.\n\n"
                + json.dumps(payload, ensure_ascii=False, indent=1)
            )
            async with gate:
                return await self._model.structured(
                    system=system, prompt=prompt, schema=SCHEMA, max_tokens=DRAFT_TOKENS
                )

        replies = await asyncio.gather(*(run(b) for b in batches), return_exceptions=True)
        failures = [r for r in replies if isinstance(r, BaseException)]
        for failure in failures:
            if not isinstance(failure, ProviderUnavailable):
                raise failure
        if len(failures) == len(replies):
            raise ProviderUnavailable("Comment drafts aren't available right now. Try again soon.")
        drafted: dict[str, str] = {}
        tokens_in = tokens_out = 0
        model = ""
        for reply in replies:
            if isinstance(reply, BaseException):
                continue
            model = reply.model
            tokens_in += reply.input_tokens
            tokens_out += reply.output_tokens
            for item in reply.data.get("comments", []):
                key, text = item.get("key"), item.get("comment")
                if key in keyed and isinstance(text, str):
                    try:
                        clean = comment_text(text)
                    except ValidationFailed:
                        continue
                    if clean:
                        drafted[key] = clean
        field = "class_teacher" if which is Which.TEACHER else "head"
        drafts = [
            DraftView(
                student_id=UUID(card["student"]["id"]),
                name=card["student"]["name"],
                current=(card.get("comments") or {}).get(field),
                draft=drafted.get(key),
            )
            for key, card in keyed.items()
        ]
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            uow.audit(
                audit.by(
                    actor,
                    "insights.comment_drafts_made",
                    target_type="school_class",
                    target_id=class_id,
                    term_id=str(term_id),
                    which=which.value,
                    students=len(cards),
                    drafted=len(drafted),
                    model=model,
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                )
            )
            await uow.commit()
        return DraftsView(term_id=term_id, class_id=class_id, which=which.value, drafts=drafts)
