"""The AI tutor.

Students (and parents, for their own child) start a session on a topic from one of their class's
subjects, chat with the tutor, ask for practice questions and answer them. Every session comes
with video picks and notes on how to use them. Progress shows mastery per topic and weak areas.

The tutor needs the ``ai.tutor`` feature on the school's plan and the "AI tutor" feature on the
learner's section. Leaders with ``tutor:manage`` set the daily allowance and see usage.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from app.domain.tutoring.limits import MAX_DAILY, MIN_DAILY
from app.domain.tutoring.sessions import MAX_MESSAGE, Mode, SessionStatus
from app.presentation.http.dependencies.auth import SchoolPrincipal, require_feature
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.presentation.http.v1.tutoring import teachers

FEATURE = "ai.tutor"

router = APIRouter(prefix="/tutor", tags=["tutor"])
learning = APIRouter(dependencies=[Depends(require_feature(FEATURE))])


class StartRequest(ApiModel):
    learner_id: UUID | None = Field(default=None, description="A parent's child; students omit it")
    subject_id: UUID
    topic: str = Field(min_length=1, max_length=160, examples=["Simultaneous equations"])
    mode: Mode = Mode.EXPLAIN


class MessageRequest(ApiModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE)


class AnswerRequest(ApiModel):
    choice: int = Field(ge=0, le=4)


class VideoQuery(ApiModel):
    learner_id: UUID | None = None
    subject_id: UUID
    topic: str = Field(min_length=1, max_length=160)


class PickModel(ApiModel):
    video_id: str
    title: str
    channel: str
    url: str
    embed_url: str
    thumbnail_url: str
    duration_seconds: int | None
    purpose: str
    how_to_use: str
    focus_on: list[str]


class GuideModel(ApiModel):
    grade: str
    subject: str
    topic: str
    intro: str
    picks: list[PickModel]
    search_phrases: list[str]
    generated_at: str


class TurnModel(ApiModel):
    seq: int
    speaker: str
    text: str
    created_at: datetime
    question_id: UUID | None


class QuestionModel(ApiModel):
    id: UUID
    stem: str
    choices: list[str]
    difficulty: int
    asked_at: datetime
    chosen_index: int | None
    correct: bool | None
    answer_index: int | None
    explanation: str | None


class SessionModel(ApiModel):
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
    turns: list[TurnModel] | None = None
    questions: list[QuestionModel] | None = None
    videos: GuideModel | None = None


class SessionPage(ApiModel):
    items: list[SessionModel]
    next_cursor: str | None


class ReplyModel(ApiModel):
    turns: list[TurnModel]


class AnswerModel(ApiModel):
    correct: bool
    answer_index: int
    explanation: str
    mastery_score: float
    mastery_level: str
    feedback: TurnModel


class MasteryModel(ApiModel):
    subject: str
    topic: str
    attempts: int
    correct: int
    score: float
    level: str
    weak: bool
    updated_at: datetime


class ProgressModel(ApiModel):
    learner_id: UUID
    topics: list[MasteryModel]
    weak_topics: list[MasteryModel]
    sessions_this_week: int
    messages_today: int
    daily_allowance: int


class SettingsModel(ApiModel):
    daily_messages: int = Field(ge=MIN_DAILY, le=MAX_DAILY)
    parents_may_use: bool


class UsageModel(ApiModel):
    since: date
    learners: int
    messages: int
    input_tokens: int
    output_tokens: int


@learning.post("/sessions", response_model=SessionModel, status_code=201)
async def start_session(
    body: StartRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SessionModel:
    view = await uc.tutor.start(
        principal,
        learner_id=body.learner_id,
        subject_id=body.subject_id,
        topic=body.topic,
        mode=body.mode,
    )
    return SessionModel.model_validate(view)


@learning.get("/sessions", response_model=SessionPage)
async def list_sessions(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    learner_id: Annotated[UUID | None, Query()] = None,
    status: Annotated[SessionStatus | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> SessionPage:
    page = await uc.tutor.sessions(
        principal, learner_id=learner_id, status=status, cursor=cursor, limit=limit
    )
    return SessionPage(
        items=[SessionModel.model_validate(s) for s in page.items], next_cursor=page.next_cursor
    )


@learning.get("/sessions/{session_id}", response_model=SessionModel)
async def get_session(
    session_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> SessionModel:
    return SessionModel.model_validate(await uc.tutor.session(principal, session_id))


@learning.post("/sessions/{session_id}/messages", response_model=ReplyModel)
async def send_message(
    session_id: UUID, body: MessageRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ReplyModel:
    turns = await uc.tutor.send(principal, session_id, text=body.text)
    return ReplyModel(turns=[TurnModel.model_validate(t) for t in turns])


@learning.post("/sessions/{session_id}/questions", response_model=QuestionModel, status_code=201)
async def ask_question(
    session_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> QuestionModel:
    return QuestionModel.model_validate(await uc.tutor.practice(principal, session_id))


@learning.post("/sessions/{session_id}/questions/{question_id}/answer", response_model=AnswerModel)
async def answer_question(
    session_id: UUID,
    question_id: UUID,
    body: AnswerRequest,
    principal: SchoolPrincipal,
    uc: UseCasesDep,
) -> AnswerModel:
    view = await uc.tutor.answer(principal, session_id, question_id, choice=body.choice)
    return AnswerModel.model_validate(view)


@learning.post("/sessions/{session_id}/end", response_model=SessionModel)
async def end_session(
    session_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> SessionModel:
    return SessionModel.model_validate(await uc.tutor.end(principal, session_id))


@learning.get("/sessions/{session_id}/videos", response_model=GuideModel)
async def session_videos(
    session_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> GuideModel:
    return GuideModel.model_validate(await uc.tutor.videos(principal, session_id))


@learning.get("/videos", response_model=GuideModel)
async def topic_videos(
    query: Annotated[VideoQuery, Query()], principal: SchoolPrincipal, uc: UseCasesDep
) -> GuideModel:
    view = await uc.video_guides.for_learner(
        principal, learner_id=query.learner_id, subject_id=query.subject_id, topic=query.topic
    )
    return GuideModel.model_validate(view)


@learning.get("/progress", response_model=ProgressModel)
async def progress(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    learner_id: Annotated[UUID | None, Query()] = None,
) -> ProgressModel:
    return ProgressModel.model_validate(await uc.tutor.progress(principal, learner_id))


@router.get("/settings", response_model=SettingsModel)
async def get_settings(principal: SchoolPrincipal, uc: UseCasesDep) -> SettingsModel:
    return SettingsModel.model_validate(await uc.tutor.settings(principal))


@router.put("/settings", response_model=SettingsModel)
async def put_settings(
    body: SettingsModel, principal: SchoolPrincipal, uc: UseCasesDep
) -> SettingsModel:
    view = await uc.tutor.set_settings(principal, **body.model_dump())
    return SettingsModel.model_validate(view)


@router.get("/usage", response_model=UsageModel)
async def usage(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
) -> UsageModel:
    return UsageModel.model_validate(await uc.tutor.usage(principal, days=days))


router.include_router(learning)
router.include_router(teachers.router)
