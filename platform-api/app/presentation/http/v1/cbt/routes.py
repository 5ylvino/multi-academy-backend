"""Computer-based tests: the question bank, exams, sitting them and results.

Answers are saved as the student goes (``PUT /cbt/attempts/{id}/answers``), so a dropped
connection loses nothing. The server keeps the clock: ``seconds_left`` comes back with every save.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, Field

from app.domain.cbt.exams import ExamKind, ExamStatus, ResultsPolicy
from app.domain.cbt.questions import Difficulty, QuestionKind, QuestionStatus
from app.presentation.http.dependencies.auth import SchoolPrincipal
from app.presentation.http.dependencies.context import UseCasesDep
from app.presentation.http.v1.schemas import ApiModel
from app.use_cases.cbt.bank import QuestionInput
from app.use_cases.cbt.exams import ExamInput, ItemInput

router = APIRouter(prefix="/cbt", tags=["cbt"])

Points = Annotated[Decimal, Field(gt=0, le=100, max_digits=5, decimal_places=2)]


# ---- question bank -------------------------------------------------------------------------------


class QuestionRequest(ApiModel):
    kind: Literal["single_choice", "multiple_choice", "true_false", "numeric", "short_text"]
    prompt: str = Field(min_length=1, max_length=4000)
    options: list[Annotated[str, Field(max_length=500)]] | None = Field(default=None, max_length=8)
    correct: list[Annotated[int, Field(ge=0, le=7)]] | None = Field(
        default=None, max_length=8, description="Indexes of the right options (from 0)."
    )
    value: str | None = Field(default=None, max_length=40, description="For numeric questions.")
    tolerance: str | None = Field(default=None, max_length=40)
    accepted: list[Annotated[str, Field(max_length=200)]] | None = Field(
        default=None, max_length=10, description="For short-text questions."
    )
    explanation: str | None = Field(default=None, max_length=2000)
    points: Points = Decimal("1")
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    topic: str | None = Field(default=None, max_length=120)

    def to_input(self) -> QuestionInput:
        return QuestionInput(
            kind=QuestionKind(self.kind),
            prompt=self.prompt,
            options=self.options,
            correct=self.correct,
            value=self.value,
            tolerance=self.tolerance,
            accepted=self.accepted,
            explanation=self.explanation,
            points=self.points,
            difficulty=Difficulty(self.difficulty),
            topic=self.topic,
        )


class NewQuestionRequest(QuestionRequest):
    subject_id: UUID


class OptionModel(ApiModel):
    id: str
    text: str


class QuestionResponse(ApiModel):
    id: UUID
    subject_id: UUID
    school_level: str
    topic: str | None
    kind: str
    prompt: str
    options: list[OptionModel]
    answer: list[str]
    explanation: str | None
    points: Decimal
    difficulty: str
    status: str
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    version: int


class QuestionPage(ApiModel):
    items: list[QuestionResponse]
    next_cursor: str | None


@router.post("/questions", response_model=QuestionResponse, status_code=201)
async def create_question(
    body: NewQuestionRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> QuestionResponse:
    view = await uc.question_bank.create(
        principal, subject_id=body.subject_id, question=body.to_input()
    )
    return QuestionResponse.model_validate(view)


@router.get("/questions", response_model=QuestionPage)
async def list_questions(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    subject_id: UUID | None = None,
    topic: Annotated[str | None, Query(max_length=120)] = None,
    difficulty: Literal["easy", "medium", "hard"] | None = None,
    status: Literal["active", "retired"] | None = "active",
    q: Annotated[str | None, Query(max_length=100, description="Search the question text")] = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> QuestionPage:
    page = await uc.question_bank.list_questions(
        principal,
        subject_id=subject_id,
        topic=topic,
        difficulty=Difficulty(difficulty) if difficulty else None,
        status=QuestionStatus(status) if status else None,
        search=q,
        cursor=cursor,
        limit=limit,
    )
    return QuestionPage.model_validate(page)


@router.get("/questions/{question_id}", response_model=QuestionResponse)
async def get_question(
    question_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> QuestionResponse:
    return QuestionResponse.model_validate(await uc.question_bank.get(principal, question_id))


@router.put("/questions/{question_id}", response_model=QuestionResponse)
async def update_question(
    question_id: UUID, body: QuestionRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> QuestionResponse:
    view = await uc.question_bank.update(principal, question_id, body.to_input())
    return QuestionResponse.model_validate(view)


@router.post("/questions/{question_id}/retire", response_model=QuestionResponse)
async def retire_question(
    question_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> QuestionResponse:
    return QuestionResponse.model_validate(await uc.question_bank.retire(principal, question_id))


# ---- exams ---------------------------------------------------------------------------------------


class ExamRequest(ApiModel):
    title: str = Field(min_length=3, max_length=160)
    instructions: str | None = Field(default=None, max_length=4000)
    class_ids: list[UUID] = Field(min_length=1, max_length=50)
    duration_minutes: int = Field(ge=1, le=360)
    opens_at: AwareDatetime
    closes_at: AwareDatetime
    max_attempts: int = Field(default=1, ge=1, le=10)
    shuffle_questions: bool = True
    shuffle_options: bool = True
    results_policy: Literal["after_submit", "after_close", "on_release"] = "on_release"

    def to_input(self, kind: ExamKind) -> ExamInput:
        return ExamInput(
            title=self.title,
            instructions=self.instructions,
            class_ids=frozenset(self.class_ids),
            kind=kind,
            duration_minutes=self.duration_minutes,
            opens_at=self.opens_at,
            closes_at=self.closes_at,
            max_attempts=self.max_attempts,
            shuffle_questions=self.shuffle_questions,
            shuffle_options=self.shuffle_options,
            results_policy=ResultsPolicy(self.results_policy),
        )


class NewExamRequest(ExamRequest):
    subject_id: UUID
    kind: Literal["practice", "test", "exam"]


class UpdateExamRequest(ExamRequest):
    kind: Literal["practice", "test", "exam"]


class ItemRequest(ApiModel):
    question_id: UUID
    points: Points | None = None


class ItemsRequest(ApiModel):
    items: list[ItemRequest] = Field(max_length=200)


class ExamItemModel(ApiModel):
    id: UUID
    number: int
    question_id: UUID
    points: Decimal
    kind: str
    prompt: str
    options: list[OptionModel]
    answer: list[str]
    explanation: str | None
    frozen: bool


class ExamResponse(ApiModel):
    id: UUID
    title: str
    instructions: str | None
    subject_id: UUID
    school_level: str
    class_ids: list[UUID]
    term_id: UUID | None
    kind: str
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    max_attempts: int
    shuffle_questions: bool
    shuffle_options: bool
    results_policy: str
    status: str
    created_by: UUID
    created_at: datetime
    published_by: UUID | None
    published_at: datetime | None
    results_released_at: datetime | None
    question_count: int
    total_points: Decimal
    items: list[ExamItemModel]


class ExamPage(ApiModel):
    items: list[ExamResponse]
    next_cursor: str | None


class StudentResultModel(ApiModel):
    student_id: UUID
    full_name: str
    class_id: UUID
    status: str
    attempts: int
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None
    submitted_at: datetime | None
    auto_submitted: bool
    attempt_id: UUID | None


class ItemStatsModel(ApiModel):
    item_id: UUID
    number: int
    answered: int
    correct: int
    percent_correct: Decimal | None
    option_picks: dict[str, int]


class ExamResultsResponse(ApiModel):
    exam_id: UUID
    students: list[StudentResultModel]
    sat: int
    expected: int
    average_percent: Decimal | None
    highest_percent: Decimal | None
    lowest_percent: Decimal | None
    items: list[ItemStatsModel]


@router.post("/exams", response_model=ExamResponse, status_code=201)
async def create_exam(
    body: NewExamRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamResponse:
    view = await uc.cbt_exams.create(
        principal, subject_id=body.subject_id, data=body.to_input(ExamKind(body.kind))
    )
    return ExamResponse.model_validate(view)


@router.get("/exams", response_model=ExamPage)
async def list_exams(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    subject_id: UUID | None = None,
    status: Literal["draft", "published", "cancelled"] | None = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ExamPage:
    page = await uc.cbt_exams.list_exams(
        principal,
        subject_id=subject_id,
        status=ExamStatus(status) if status else None,
        cursor=cursor,
        limit=limit,
    )
    return ExamPage.model_validate(page)


@router.get("/exams/{exam_id}", response_model=ExamResponse)
async def get_exam(exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> ExamResponse:
    return ExamResponse.model_validate(await uc.cbt_exams.get(principal, exam_id))


@router.put("/exams/{exam_id}", response_model=ExamResponse)
async def update_exam(
    exam_id: UUID, body: UpdateExamRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamResponse:
    view = await uc.cbt_exams.update(principal, exam_id, body.to_input(ExamKind(body.kind)))
    return ExamResponse.model_validate(view)


@router.put("/exams/{exam_id}/questions", response_model=ExamResponse)
async def set_exam_questions(
    exam_id: UUID, body: ItemsRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamResponse:
    items = [ItemInput(question_id=i.question_id, points=i.points) for i in body.items]
    return ExamResponse.model_validate(await uc.cbt_exams.set_items(principal, exam_id, items))


@router.post("/exams/{exam_id}/publish", response_model=ExamResponse)
async def publish_exam(exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> ExamResponse:
    return ExamResponse.model_validate(await uc.cbt_exams.publish(principal, exam_id))


@router.post("/exams/{exam_id}/cancel", response_model=ExamResponse)
async def cancel_exam(exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> ExamResponse:
    return ExamResponse.model_validate(await uc.cbt_exams.cancel(principal, exam_id))


@router.post("/exams/{exam_id}/close", response_model=ExamResponse)
async def close_exam(exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> ExamResponse:
    return ExamResponse.model_validate(await uc.cbt_exams.close_now(principal, exam_id))


@router.post("/exams/{exam_id}/release", response_model=ExamResponse)
async def release_exam_results(
    exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamResponse:
    return ExamResponse.model_validate(await uc.cbt_exams.release_results(principal, exam_id))


@router.get("/exams/{exam_id}/results", response_model=ExamResultsResponse)
async def exam_results(
    exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> ExamResultsResponse:
    return ExamResultsResponse.model_validate(await uc.cbt_exams.results(principal, exam_id))


# ---- sitting -------------------------------------------------------------------------------------


class MyExamModel(ApiModel):
    exam_id: UUID
    title: str
    subject_id: UUID
    kind: str
    duration_minutes: int
    opens_at: datetime
    closes_at: datetime
    state: str
    attempts_used: int
    attempts_allowed: int
    can_start: bool
    in_progress_attempt_id: UUID | None
    results_visible: bool
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None


class PaperQuestionModel(ApiModel):
    item_id: UUID
    number: int
    kind: str
    prompt: str
    options: list[OptionModel]
    points: Decimal
    answer: list[str] | str | None


class PaperResponse(ApiModel):
    attempt_id: UUID
    exam_id: UUID
    title: str
    instructions: str | None
    attempt_no: int
    started_at: datetime
    deadline_at: datetime
    seconds_left: int
    questions: list[PaperQuestionModel]


class AnswerRequest(ApiModel):
    item_id: UUID
    answer: list[Annotated[str, Field(max_length=8)]] | Annotated[str, Field(max_length=200)] = (
        Field(
            description="Option ids for choice questions; text for numeric and short-text. "
            "An empty list or string clears the answer."
        )
    )


class AnswersRequest(ApiModel):
    answers: list[AnswerRequest] = Field(min_length=1, max_length=200)


class SaveResponse(ApiModel):
    saved: int
    answered: int
    seconds_left: int


class ReviewQuestionModel(ApiModel):
    item_id: UUID
    number: int
    kind: str
    prompt: str
    options: list[OptionModel]
    points: Decimal
    your_answer: list[str] | str | None
    right_answer: list[str]
    explanation: str | None
    marks: Decimal


class AttemptResultResponse(ApiModel):
    attempt_id: UUID
    exam_id: UUID
    status: str
    submitted_at: datetime | None
    auto_submitted: bool
    results_visible: bool
    score: Decimal | None
    max_score: Decimal | None
    percent: Decimal | None
    questions: list[ReviewQuestionModel]


@router.get("/my-exams", response_model=list[MyExamModel])
async def my_exams(
    principal: SchoolPrincipal,
    uc: UseCasesDep,
    student_id: Annotated[UUID | None, Query(description="A parent's child")] = None,
) -> list[MyExamModel]:
    views = await uc.cbt_taking.exams_for(principal, student_id)
    return [MyExamModel.model_validate(v) for v in views]


@router.post("/exams/{exam_id}/attempts", response_model=PaperResponse)
async def start_attempt(
    exam_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> PaperResponse:
    """Starts an attempt, or returns the one already open (safe to call again)."""
    return PaperResponse.model_validate(await uc.cbt_taking.start(principal, exam_id))


@router.get("/attempts/{attempt_id}/paper", response_model=PaperResponse)
async def get_paper(attempt_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep) -> PaperResponse:
    return PaperResponse.model_validate(await uc.cbt_taking.paper(principal, attempt_id))


@router.put("/attempts/{attempt_id}/answers", response_model=SaveResponse)
async def save_answers(
    attempt_id: UUID, body: AnswersRequest, principal: SchoolPrincipal, uc: UseCasesDep
) -> SaveResponse:
    answers: list[tuple[UUID, Any]] = [(a.item_id, a.answer) for a in body.answers]
    return SaveResponse.model_validate(await uc.cbt_taking.save(principal, attempt_id, answers))


@router.post("/attempts/{attempt_id}/submit", response_model=AttemptResultResponse)
async def submit_attempt(
    attempt_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> AttemptResultResponse:
    return AttemptResultResponse.model_validate(await uc.cbt_taking.submit(principal, attempt_id))


@router.get("/attempts/{attempt_id}", response_model=AttemptResultResponse)
async def review_attempt(
    attempt_id: UUID, principal: SchoolPrincipal, uc: UseCasesDep
) -> AttemptResultResponse:
    return AttemptResultResponse.model_validate(await uc.cbt_taking.review(principal, attempt_id))
