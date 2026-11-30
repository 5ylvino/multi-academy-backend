"""The AI tutor: sessions on a topic, conversation, practice questions and progress.

A model call can take many seconds, so it never runs inside a database transaction:

1. A short transaction checks access and the day's allowance, and claims the session.
2. The model writes its reply, with no connection held.
3. A second transaction stores both turns, counts the usage and releases the claim. If the model
   failed, it only releases the claim and the learner can try again.

Answers to practice questions are marked here, not by the model, and move the learner's mastery.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

import structlog

from app.domain.shared.errors import NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import Page
from app.domain.tutoring.limits import TutorSettings, check_allowance
from app.domain.tutoring.mastery import Mastery, weakest
from app.domain.tutoring.sessions import (
    MAX_REPLY,
    Mode,
    PracticeQuestion,
    SessionStatus,
    Speaker,
    Turn,
    TutorSession,
    check_message,
)
from app.domain.tutoring.topics import TopicRef
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    ChatTurn,
    Clock,
    ModelReply,
    SchoolTime,
    Scope,
    TutorModel,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal
from app.use_cases.tutoring import prompts
from app.use_cases.tutoring.learners import (
    MANAGE,
    Learner,
    learner_context,
    learner_for,
    may_view,
    require_consent,
)
from app.use_cases.tutoring.videos import GuideView, VideoGuides, guide_view

_log = structlog.get_logger(__name__)

HISTORY = 24
REPLY_TOKENS = 8000
QUESTION_TOKENS = 4000
MAX_OPEN = 5
MAX_PAGE = 50
_LETTERS = "ABCDE"


@dataclass(frozen=True, slots=True)
class TurnView:
    seq: int
    speaker: str
    text: str
    created_at: datetime
    question_id: UUID | None


@dataclass(frozen=True, slots=True)
class QuestionView:
    id: UUID
    stem: str
    choices: list[str]
    difficulty: int
    asked_at: datetime
    chosen_index: int | None
    correct: bool | None
    #: Shown only once answered.
    answer_index: int | None
    explanation: str | None


@dataclass(frozen=True, slots=True)
class SessionView:
    id: UUID
    learner_id: UUID
    grade: str
    subject: str
    subject_id: UUID | None
    topic: str
    mode: str
    status: str
    started_at: datetime
    last_turn_at: datetime
    turn_count: int
    turns: list[TurnView] | None = None
    questions: list[QuestionView] | None = None
    videos: GuideView | None = None


@dataclass(frozen=True, slots=True)
class AnswerView:
    correct: bool
    answer_index: int
    explanation: str
    mastery_score: float
    mastery_level: str
    feedback: TurnView


@dataclass(frozen=True, slots=True)
class MasteryView:
    subject: str
    topic: str
    attempts: int
    correct: int
    score: float
    level: str
    weak: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ProgressView:
    learner_id: UUID
    topics: list[MasteryView]
    weak_topics: list[MasteryView]
    sessions_this_week: int
    messages_today: int
    daily_allowance: int


@dataclass(frozen=True, slots=True)
class SettingsView:
    daily_messages: int
    parents_may_use: bool


@dataclass(frozen=True, slots=True)
class UsageView:
    since: date
    learners: int
    messages: int
    input_tokens: int
    output_tokens: int


def _turn_view(t: Turn) -> TurnView:
    return TurnView(
        seq=t.seq,
        speaker=t.speaker.value,
        text=t.text,
        created_at=t.created_at,
        question_id=t.question_id,
    )


def _question_view(q: PracticeQuestion) -> QuestionView:
    return QuestionView(
        id=q.id,
        stem=q.stem,
        choices=list(q.choices),
        difficulty=q.difficulty,
        asked_at=q.asked_at,
        chosen_index=q.chosen_index,
        correct=q.correct,
        answer_index=q.answer_index if q.answered else None,
        explanation=q.explanation if q.answered else None,
    )


def _session_view(
    s: TutorSession,
    *,
    turns: list[Turn] | None = None,
    questions: list[PracticeQuestion] | None = None,
    videos: GuideView | None = None,
) -> SessionView:
    return SessionView(
        id=s.id,
        learner_id=s.learner_id,
        grade=s.topic.grade,
        subject=s.topic.subject,
        subject_id=s.subject_id,
        topic=s.topic.topic,
        mode=s.mode.value,
        status=s.status.value,
        started_at=s.started_at,
        last_turn_at=s.last_turn_at,
        turn_count=s.turn_count,
        turns=[_turn_view(t) for t in turns] if turns is not None else None,
        questions=[_question_view(q) for q in questions] if questions is not None else None,
        videos=videos,
    )


def _mastery_view(m: Mastery) -> MasteryView:
    return MasteryView(
        subject=m.subject,
        topic=m.topic,
        attempts=m.attempts,
        correct=m.correct,
        score=m.score,
        level=m.level.value,
        weak=m.weak,
        updated_at=m.updated_at,
    )


def _difficulty(m: Mastery | None) -> int:
    if m is None or m.attempts < 2:
        return 1 if m is None or m.score < 50 else 2
    if m.score < 45:
        return 1
    return 2 if m.score < 75 else 3


def _question_text(q: PracticeQuestion) -> str:
    options = "\n".join(f"{_LETTERS[i]}) {c}" for i, c in enumerate(q.choices))
    return f"Practice question:\n\n{q.stem}\n\n{options}"


@dataclass(frozen=True, slots=True)
class _Claim:
    session: TutorSession
    learner: Learner
    system: str
    conversation: list[ChatTurn]
    day: date


class AiTutor:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        school_time: SchoolTime,
        model: TutorModel,
        guides: VideoGuides,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._school_time = school_time
        self._model = model
        self._guides = guides

    async def _today(self, tenant_id: UUID) -> date:
        return (await self._school_time.now_local(tenant_id)).date()

    async def _session_for_learner(
        self, uow: UnitOfWork, actor: Principal, session_id: UUID, *, for_update: bool = False
    ) -> tuple[TutorSession, TutorSettings]:
        """A session the actor may work in: their own, or (if allowed) their child's."""
        session = await uow.tutoring.get_session(session_id, for_update=for_update)
        if session is None:
            raise NotFound("Session not found.")
        settings = await uow.tutoring.settings()
        try:
            await learner_for(uow, actor, session.learner_id, settings)
        except PermissionDenied as exc:
            raise NotFound("Session not found.") from exc
        return session, settings

    async def _system(self, uow: UnitOfWork, session: TutorSession, learner: Learner) -> str:
        known = await uow.tutoring.mastery(session.learner_id, subject=session.topic.subject)
        return prompts.tutor_system(
            first_name=learner.first_name,
            topic=session.topic,
            mode=session.mode,
            weak_topics=[m.topic for m in weakest(known, 4)],
        )

    async def _finish(
        self,
        tenant_id: UUID,
        claim: _Claim,
        reply: ModelReply | None,
        *,
        learner_text: str | None,
    ) -> list[Turn]:
        """Store an exchange (or just release the claim when the model failed)."""
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            session = await uow.tutoring.get_session(claim.session.id, for_update=True)
            if session is None:
                raise NotFound("Session not found.")
            if reply is None:
                session.release()
                if session.turn_count == 0:
                    session.end()
                await uow.tutoring.save_session(session)
                # audit: not needed. Releases a claim after a failed model call; nothing stored.
                await uow.commit()
                return []
            turns: list[Turn] = []
            seq = session.turn_count
            if learner_text is not None:
                seq += 1
                turns.append(Turn(session.id, seq, Speaker.LEARNER, learner_text, now))
            seq += 1
            turns.append(Turn(session.id, seq, Speaker.TUTOR, reply.text[:MAX_REPLY], now))
            await uow.tutoring.add_turns(turns)
            session.record_exchange(
                turns=len(turns),
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                now=now,
            )
            await uow.tutoring.save_session(session)
            await uow.tutoring.add_usage(
                session.learner_id,
                claim.day,
                messages=1,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
            )
            # audit: not needed. The conversation itself is the record (append-only turns).
            await uow.commit()
        if reply.declined:
            _log.info("tutor_reply_declined", session_id=str(session.id))
        return turns

    async def _ask(self, tenant_id: UUID, claim: _Claim, *, learner_text: str) -> list[Turn]:
        try:
            reply = await self._model.reply(
                system=claim.system,
                conversation=[*claim.conversation, ChatTurn("user", learner_text)],
                max_tokens=REPLY_TOKENS,
            )
        except BaseException:
            await self._finish(tenant_id, claim, None, learner_text=None)
            raise
        return await self._finish(tenant_id, claim, reply, learner_text=learner_text)

    # ---- sessions ------------------------------------------------------------------------------

    async def start(
        self,
        actor: Principal,
        *,
        learner_id: UUID | None,
        subject_id: UUID,
        topic: str,
        mode: Mode,
    ) -> SessionView:
        tenant = actor.school_tenant_id
        now = self._clock.now()
        day = await self._today(tenant)
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            settings = await uow.tutoring.settings()
            learner_ref = await learner_for(uow, actor, learner_id, settings)
            await require_consent(uow, learner_ref, day)
            learner = await learner_context(uow, learner_ref)
            subject = learner.subjects.get(subject_id)
            if subject is None:
                raise ValidationFailed(
                    "Choose one of your class's subjects.", details={"field": "subject_id"}
                )
            ref = TopicRef.of(grade=learner.grade, subject=subject, topic=topic)
            check_allowance(settings, await uow.tutoring.usage(learner.id, day))
            # Keep a learner's open sessions few: end idle ones, then the oldest beyond the cap.
            still_open = []
            for old in await uow.tutoring.open_sessions(learner.id):
                if old.idle(now) or (old.claimed_at is None and old.turn_count == 0):
                    old.end()
                    await uow.tutoring.save_session(old)
                else:
                    still_open.append(old)
            for old in still_open[: max(0, len(still_open) - (MAX_OPEN - 1))]:
                if old.claimed_at is None:
                    old.end()
                    await uow.tutoring.save_session(old)
            session = TutorSession.start(
                tenant_id=tenant,
                learner_id=learner.id,
                started_by=actor.user_id,
                topic=ref,
                grade_level=learner.grade_level,
                subject_id=subject_id,
                mode=mode,
                now=now,
            )
            session.claim(now)
            await uow.tutoring.add_session(session)
            system = await self._system(uow, session, learner)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.session_started",
                    target_type="tutor_session",
                    target_id=session.id,
                    learner_id=str(learner.id),
                    subject=ref.subject,
                    topic=ref.topic,
                    mode=mode.value,
                )
            )
            await uow.commit()
        claim = _Claim(session=session, learner=learner, system=system, conversation=[], day=day)
        opening = prompts.opening_message(ref, mode)
        turns_task = asyncio.ensure_future(self._ask(tenant, claim, learner_text=opening))
        videos: GuideView | None = None
        try:
            videos = guide_view(await self._guides.guide(tenant, ref))
        except Exception:
            _log.warning("tutor_videos_unavailable", topic_key=ref.key, exc_info=True)
        turns = await turns_task
        session.record_exchange(turns=len(turns), input_tokens=0, output_tokens=0, now=now)
        return _session_view(session, turns=turns, questions=[], videos=videos)

    async def send(self, actor: Principal, session_id: UUID, *, text: str) -> list[TurnView]:
        message = check_message(text)
        tenant = actor.school_tenant_id
        now = self._clock.now()
        day = await self._today(tenant)
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            session, settings = await self._session_for_learner(
                uow, actor, session_id, for_update=True
            )
            await require_consent(uow, session.learner_id, day)
            check_allowance(settings, await uow.tutoring.usage(session.learner_id, day))
            session.claim(now)
            await uow.tutoring.save_session(session)
            learner = await learner_context(uow, session.learner_id)
            history = await uow.tutoring.turns(session.id, last=HISTORY)
            system = await self._system(uow, session, learner)
            # audit: not needed. Claims the session for one exchange; the turns are the record.
            await uow.commit()
        conversation = [
            ChatTurn("user" if t.speaker is Speaker.LEARNER else "assistant", t.text)
            for t in history
        ]
        # The model expects the conversation to start with the learner.
        while conversation and conversation[0].role != "user":
            conversation.pop(0)
        claim = _Claim(
            session=session, learner=learner, system=system, conversation=conversation, day=day
        )
        turns = await self._ask(tenant, claim, learner_text=message)
        return [_turn_view(t) for t in turns]

    async def practice(self, actor: Principal, session_id: UUID) -> QuestionView:
        tenant = actor.school_tenant_id
        now = self._clock.now()
        day = await self._today(tenant)
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            session, settings = await self._session_for_learner(
                uow, actor, session_id, for_update=True
            )
            await require_consent(uow, session.learner_id, day)
            check_allowance(settings, await uow.tutoring.usage(session.learner_id, day))
            session.claim(now, turns=1)
            await uow.tutoring.save_session(session)
            learner = await learner_context(uow, session.learner_id)
            system = await self._system(uow, session, learner)
            known = await uow.tutoring.get_mastery(
                session.learner_id, session.topic.subject, session.topic.topic
            )
            recent = [q.stem[:200] for q in (await uow.tutoring.questions(session.id))[-8:]]
            # audit: not needed. Claims the session while the question is written.
            await uow.commit()
        claim = _Claim(session=session, learner=learner, system=system, conversation=[], day=day)
        difficulty = _difficulty(known)
        try:
            reply = await self._model.structured(
                system=system,
                prompt=prompts.question_prompt(
                    topic=session.topic, difficulty=difficulty, recent=recent
                ),
                schema=prompts.QUESTION_SCHEMA,
                max_tokens=QUESTION_TOKENS,
            )
            raw_choices = reply.data.get("choices")
            answer_index = reply.data.get("answer_index")
            question = PracticeQuestion.create(
                tenant_id=tenant,
                session_id=session.id,
                learner_id=session.learner_id,
                stem=str(reply.data.get("stem", "")),
                choices=[str(c) for c in raw_choices] if isinstance(raw_choices, list) else [],
                answer_index=answer_index if isinstance(answer_index, int) else -1,
                explanation=str(reply.data.get("explanation", "")),
                difficulty=difficulty,
                now=self._clock.now(),
            )
        except BaseException:
            await self._finish(tenant, claim, None, learner_text=None)
            raise
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            stored = await uow.tutoring.get_session(session.id, for_update=True)
            if stored is None:
                raise NotFound("Session not found.")
            await uow.tutoring.add_question(question)
            turn = Turn(
                stored.id,
                stored.turn_count + 1,
                Speaker.TUTOR,
                _question_text(question),
                question.asked_at,
                question.id,
            )
            await uow.tutoring.add_turns([turn])
            stored.record_exchange(
                turns=1,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                now=question.asked_at,
            )
            await uow.tutoring.save_session(stored)
            await uow.tutoring.add_usage(
                stored.learner_id,
                day,
                messages=1,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
            )
            # audit: not needed. The question and its turn are the record.
            await uow.commit()
        return _question_view(question)

    async def answer(
        self, actor: Principal, session_id: UUID, question_id: UUID, *, choice: int
    ) -> AnswerView:
        tenant = actor.school_tenant_id
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            session, _ = await self._session_for_learner(uow, actor, session_id, for_update=True)
            question = await uow.tutoring.get_question(question_id, for_update=True)
            if question is None or question.session_id != session.id:
                raise NotFound("Question not found.")
            # Marking doesn't call the model, but it adds turns, so it waits for any reply.
            session.claim(now)
            correct = question.answer(choice, now)
            await uow.tutoring.save_question(question)
            mastery = await uow.tutoring.get_mastery(
                session.learner_id, session.topic.subject, session.topic.topic, for_update=True
            ) or Mastery(
                tenant_id=tenant,
                learner_id=session.learner_id,
                subject=session.topic.subject,
                topic=session.topic.topic,
                updated_at=now,
            )
            mastery.record(correct=correct, difficulty=question.difficulty, now=now)
            await uow.tutoring.save_mastery(mastery)
            right = f"{_LETTERS[question.answer_index]}) {question.choices[question.answer_index]}"
            feedback = (
                f"Correct! {question.explanation}"
                if correct
                else f"Not quite. The answer is {right}.\n\n{question.explanation}"
            )
            mine = f"My answer: {_LETTERS[choice]}) {question.choices[choice]}"
            turns = [
                Turn(session.id, session.turn_count + 1, Speaker.LEARNER, mine, now, question.id),
                Turn(session.id, session.turn_count + 2, Speaker.TUTOR, feedback, now, question.id),
            ]
            await uow.tutoring.add_turns(turns)
            session.record_exchange(turns=2, input_tokens=0, output_tokens=0, now=now)
            await uow.tutoring.save_session(session)
            # audit: not needed. The answer, its turns and the mastery score are the record.
            await uow.commit()
        return AnswerView(
            correct=correct,
            answer_index=question.answer_index,
            explanation=question.explanation,
            mastery_score=mastery.score,
            mastery_level=mastery.level.value,
            feedback=_turn_view(turns[1]),
        )

    async def end(self, actor: Principal, session_id: UUID) -> SessionView:
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            session, _ = await self._session_for_learner(uow, actor, session_id, for_update=True)
            session.end()
            await uow.tutoring.save_session(session)
            # audit: not needed. Closing a learner's own study session.
            await uow.commit()
        return _session_view(session)

    async def sessions(
        self,
        actor: Principal,
        *,
        learner_id: UUID | None,
        status: SessionStatus | None,
        cursor: str | None,
        limit: int,
    ) -> Page[SessionView]:
        target = learner_id or actor.user_id
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            if not await may_view(uow, actor, target):
                raise PermissionDenied("You can't see this learner's tutor sessions.")
            page = await uow.tutoring.list_sessions(
                target, status=status, cursor=cursor, limit=min(max(limit, 1), MAX_PAGE)
            )
        return Page(items=[_session_view(s) for s in page.items], next_cursor=page.next_cursor)

    async def session(self, actor: Principal, session_id: UUID) -> SessionView:
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            session = await uow.tutoring.get_session(session_id)
            if session is None or not await may_view(uow, actor, session.learner_id):
                raise NotFound("Session not found.")
            turns = await uow.tutoring.turns(session.id)
            questions = await uow.tutoring.questions(session.id)
        return _session_view(session, turns=turns, questions=questions)

    async def progress(self, actor: Principal, learner_id: UUID | None) -> ProgressView:
        tenant = actor.school_tenant_id
        target = learner_id or actor.user_id
        day = await self._today(tenant)
        async with self._uow_factory(Scope.tenant(tenant), read_only=True) as uow:
            if not await may_view(uow, actor, target):
                raise PermissionDenied("You can't see this learner's progress.")
            known = await uow.tutoring.mastery(target)
            settings = await uow.tutoring.settings()
            used = await uow.tutoring.usage(target, day)
            week = await uow.tutoring.list_sessions(target, status=None, cursor=None, limit=50)
        since = self._clock.now() - timedelta(days=7)
        return ProgressView(
            learner_id=target,
            topics=[_mastery_view(m) for m in known],
            weak_topics=[_mastery_view(m) for m in weakest(known)],
            sessions_this_week=sum(1 for s in week.items if s.started_at >= since),
            messages_today=used.messages,
            daily_allowance=settings.daily_messages,
        )

    async def videos(self, actor: Principal, session_id: UUID) -> GuideView:
        tenant = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant), read_only=True) as uow:
            session = await uow.tutoring.get_session(session_id)
            if session is None or not await may_view(uow, actor, session.learner_id):
                raise NotFound("Session not found.")
        return guide_view(await self._guides.guide(tenant, session.topic))

    # ---- school settings -----------------------------------------------------------------------

    async def settings(self, actor: Principal) -> SettingsView:
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            s = await uow.tutoring.settings()
        return SettingsView(daily_messages=s.daily_messages, parents_may_use=s.parents_may_use)

    async def set_settings(
        self, actor: Principal, *, daily_messages: int, parents_may_use: bool
    ) -> SettingsView:
        actor.require(MANAGE)
        new = TutorSettings(daily_messages=daily_messages, parents_may_use=parents_may_use)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            old = await uow.tutoring.settings()
            await uow.tutoring.save_settings(new)
            uow.audit(
                audit.by(
                    actor,
                    "tutoring.settings_changed",
                    target_type="tutor_settings",
                    target_id=actor.school_tenant_id,
                    before={
                        "daily_messages": old.daily_messages,
                        "parents_may_use": old.parents_may_use,
                    },
                    after={"daily_messages": daily_messages, "parents_may_use": parents_may_use},
                )
            )
            await uow.commit()
        return SettingsView(daily_messages=daily_messages, parents_may_use=parents_may_use)

    async def usage(self, actor: Principal, *, days: int) -> UsageView:
        actor.require(MANAGE)
        tenant = actor.school_tenant_id
        since = await self._today(tenant) - timedelta(days=min(max(days, 1), 366) - 1)
        async with self._uow_factory(Scope.tenant(tenant), read_only=True) as uow:
            learners, messages, tokens_in, tokens_out = await uow.tutoring.school_usage(since)
        return UsageView(
            since=since,
            learners=learners,
            messages=messages,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
        )
