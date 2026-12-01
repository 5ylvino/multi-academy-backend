"""External examinations: WAEC, NECO, NABTEB, JAMB, BECE and others.

- ``external_exams:manage`` (director, school admin, principals and head teachers) keeps the bodies,
  sets up each sitting, enters candidates and records or imports results. Section staff enter
  only students in their section.
- A candidate's subjects must be subjects they take at school this session (their class's core
  subjects and their own electives), at a level that sits the exam.
- Results are imported by candidate number and subject code (as the body's result sheet lists
  them), all or nothing, and can be recorded after registration closes.
- Students and their guardians see the student's own entries and results.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from app.domain.academics.structure import Subject
from app.domain.external_exams.exams import (
    DEFAULT_BODIES,
    EntryStatus,
    ExamBody,
    ExamEntry,
    ExternalExam,
    Grading,
    SubjectResult,
    body_code,
    candidate_number,
    check_result,
    is_credit,
    meets_target,
    total_score,
)
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.use_cases.academics.choices import takes
from app.use_cases.academics.sections import ensure_student_in_scope
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "external_exams:manage"
MAX_IMPORT = 5000
MAX_BODIES = 30


@dataclass(frozen=True, slots=True)
class BodyView:
    id: UUID
    code: str
    name: str
    active: bool

    @classmethod
    def of(cls, b: ExamBody) -> BodyView:
        return cls(b.id, b.code, b.name, b.active)


@dataclass(frozen=True, slots=True)
class ExamView:
    id: UUID
    body_id: UUID
    body_code: str
    name: str
    year: int
    grading: str
    grade_levels: list[str]
    min_subjects: int
    max_subjects: int
    required_codes: list[str]
    credits_needed: int
    register_by: date | None
    status: str
    candidates: int


@dataclass(frozen=True, slots=True)
class ResultView:
    subject_id: UUID
    subject_code: str
    subject_name: str
    grade: str
    credit: bool


@dataclass(frozen=True, slots=True)
class EntryView:
    id: UUID
    exam_id: UUID
    student_id: UUID
    student_name: str
    candidate_number: str | None
    status: str
    subject_ids: list[UUID]
    results: list[ResultView]
    #: Credits including every required subject; None until results are in.
    meets_target: bool | None
    #: Sum of scores, for score-graded exams (UTME); None otherwise.
    total: int | None


@dataclass(frozen=True, slots=True)
class SubjectSummary:
    subject_code: str
    subject_name: str
    sat: int
    credits: int


@dataclass(frozen=True, slots=True)
class ExamSummary:
    candidates: int
    with_results: int
    meeting_target: int
    #: Percent of candidates with results who meet the target, to one decimal place.
    target_rate: str | None
    subjects: list[SubjectSummary]


@dataclass(frozen=True, slots=True)
class ExamDetail:
    exam: ExamView
    entries: list[EntryView]
    summary: ExamSummary


@dataclass(frozen=True, slots=True)
class StudentExamView:
    exam: ExamView
    entry: EntryView


@dataclass(frozen=True, slots=True)
class ResultRow:
    candidate_number: str
    subject_code: str
    grade: str


def _exam_fields(e: ExternalExam) -> dict[str, object]:
    return {
        "name": e.name,
        "year": e.year,
        "grading": e.grading.value,
        "grade_levels": list(e.grade_levels),
        "min_subjects": e.min_subjects,
        "max_subjects": e.max_subjects,
        "required_codes": list(e.required_codes),
        "credits_needed": e.credits_needed,
        "register_by": e.register_by.isoformat() if e.register_by else None,
        "status": e.status.value,
    }


class ExternalExams:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    # ---- helpers ---------------------------------------------------------------------------

    @staticmethod
    def _require(actor: Principal) -> None:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)

    @staticmethod
    async def _exam(uow: UnitOfWork, exam_id: UUID, *, for_update: bool = False) -> ExternalExam:
        exam = await uow.external_exams.get_exam(exam_id, for_update=for_update)
        if exam is None:
            raise NotFound("Exam not found.")
        return exam

    @staticmethod
    async def _subjects(uow: UnitOfWork) -> dict[UUID, Subject]:
        return {s.id: s for s in await uow.academics.list_subjects(level=None)}

    @staticmethod
    def _exam_view(exam: ExternalExam, body: ExamBody | None, candidates: int) -> ExamView:
        return ExamView(
            id=exam.id,
            body_id=exam.body_id,
            body_code=body.code if body else "",
            name=exam.name,
            year=exam.year,
            grading=exam.grading.value,
            grade_levels=list(exam.grade_levels),
            min_subjects=exam.min_subjects,
            max_subjects=exam.max_subjects,
            required_codes=list(exam.required_codes),
            credits_needed=exam.credits_needed,
            register_by=exam.register_by,
            status=exam.status.value,
            candidates=candidates,
        )

    @staticmethod
    def _entry_view(
        exam: ExternalExam,
        entry: ExamEntry,
        results: list[SubjectResult],
        subjects: dict[UUID, Subject],
        name: str,
    ) -> EntryView:
        order = {sid: i for i, sid in enumerate(entry.subject_ids)}
        ordered = sorted(results, key=lambda r: order.get(r.subject_id, len(order)))
        codes = {sid: s.code for sid, s in subjects.items()}
        views = [
            ResultView(
                subject_id=r.subject_id,
                subject_code=codes.get(r.subject_id, ""),
                subject_name=subjects[r.subject_id].name if r.subject_id in subjects else "",
                grade=r.grade,
                credit=is_credit(exam.grading, r.grade),
            )
            for r in ordered
        ]
        return EntryView(
            id=entry.id,
            exam_id=entry.exam_id,
            student_id=entry.student_id,
            student_name=name,
            candidate_number=entry.candidate_number,
            status=entry.status.value,
            subject_ids=list(entry.subject_ids),
            results=views,
            meets_target=meets_target(exam, results, codes) if results else None,
            total=total_score(results) if results and exam.grading is Grading.SCORE_100 else None,
        )

    async def _check_subjects(
        self, uow: UnitOfWork, exam: ExternalExam, student_id: UUID, subject_ids: Iterable[UUID]
    ) -> list[UUID]:
        user = await uow.users.get(student_id)
        if user is None or SchoolRole.STUDENT.value not in user.roles:
            raise NotFound("Student not found.")
        term = await uow.academics.current_term()
        if term is None:
            raise ValidationFailed(
                "The school hasn't started this term yet.", code="no_current_term"
            )
        class_id = await uow.academics.class_of_student(student_id, term.session_id)
        cls = await uow.academics.get_class(class_id) if class_id else None
        if cls is None or cls.grade_level not in exam.grade_levels:
            raise ValidationFailed(
                "This student isn't in a class that sits this exam.",
                code="level_not_eligible",
                details={"field": "student_id"},
            )
        chosen = list(dict.fromkeys(subject_ids))
        for sid in chosen:
            subject = await uow.academics.get_subject(sid)
            if (
                subject is None
                or not subject.active
                or sid not in cls.subject_ids
                or not await takes(uow, subject, student_id, term.session_id)
            ):
                raise ValidationFailed(
                    "Choose subjects the student takes at school.",
                    code="subject_not_taken",
                    details={"field": "subject_ids", "subject_id": str(sid)},
                )
        return chosen

    # ---- bodies ----------------------------------------------------------------------------

    async def bodies(self, actor: Principal) -> list[BodyView]:
        """The school's exam bodies; the common Nigerian ones are added at first use."""
        self._require(actor)
        tenant = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            found = await uow.external_exams.bodies()
            if not found:
                found = [
                    ExamBody.create(tenant_id=tenant, code=code, name=name)
                    for code, name in DEFAULT_BODIES
                ]
                await uow.external_exams.add_bodies(found)
                # audit: not needed. The standard list, added the first time anyone looks.
                await uow.commit()
        return [BodyView.of(b) for b in sorted(found, key=lambda b: b.code)]

    async def add_body(self, actor: Principal, *, code: str, name: str) -> BodyView:
        self._require(actor)
        tenant = actor.school_tenant_id
        body = ExamBody.create(tenant_id=tenant, code=code, name=name)
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            if len(await uow.external_exams.bodies()) >= MAX_BODIES:
                raise Conflict(f"A school keeps up to {MAX_BODIES} exam bodies.")
            await uow.external_exams.add_bodies([body])
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.body_added",
                    target_type="exam_body",
                    target_id=body.id,
                    code=body.code,
                    name=body.name,
                )
            )
            await uow.commit()
        return BodyView.of(body)

    async def update_body(
        self, actor: Principal, body_id: UUID, *, name: str | None, active: bool | None
    ) -> BodyView:
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            body = await uow.external_exams.get_body(body_id)
            if body is None:
                raise NotFound("Exam body not found.")
            before = {"name": body.name, "active": body.active}
            if name is not None:
                body.rename(name)
            if active is not None:
                body.active = active
            await uow.external_exams.save_body(body)
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.body_changed",
                    target_type="exam_body",
                    target_id=body.id,
                    before=before,
                    after={"name": body.name, "active": body.active},
                )
            )
            await uow.commit()
        return BodyView.of(body)

    # ---- sittings --------------------------------------------------------------------------

    async def exams(self, actor: Principal, *, year: int | None) -> list[ExamView]:
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            bodies = {b.id: b for b in await uow.external_exams.bodies()}
            out = []
            for exam in await uow.external_exams.exams(year=year):
                entries = await uow.external_exams.entries(exam.id)
                live = sum(1 for e in entries if e.status is EntryStatus.ENTERED)
                out.append(self._exam_view(exam, bodies.get(exam.body_id), live))
        return out

    async def create_exam(
        self,
        actor: Principal,
        *,
        body_id: UUID,
        name: str,
        year: int,
        grading: Grading,
        grade_levels: list[str],
        min_subjects: int,
        max_subjects: int,
        required_codes: list[str],
        credits_needed: int,
        register_by: date | None,
    ) -> ExamView:
        self._require(actor)
        tenant = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant)) as uow:
            body = await uow.external_exams.get_body(body_id)
            if body is None or not body.active:
                raise ValidationFailed("Choose an exam body.", details={"field": "body_id"})
            known = {g.code for g in await uow.sections.grade_levels()}
            unknown = [g for g in grade_levels if g not in known]
            if unknown:
                raise ValidationFailed(
                    "Choose levels the school teaches.",
                    details={"field": "grade_levels", "unknown": unknown},
                )
            exam = ExternalExam.create(
                tenant_id=tenant,
                body_id=body.id,
                name=name,
                year=year,
                grading=grading,
                grade_levels=grade_levels,
                min_subjects=min_subjects,
                max_subjects=max_subjects,
                required_codes=[body_code(c) for c in required_codes],
                credits_needed=credits_needed,
                register_by=register_by,
                now=self._clock.now(),
            )
            await uow.external_exams.add_exam(exam)
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.exam_created",
                    target_type="external_exam",
                    target_id=exam.id,
                    body=body.code,
                    after=_exam_fields(exam),
                )
            )
            await uow.commit()
        return self._exam_view(exam, body, 0)

    async def update_exam(
        self,
        actor: Principal,
        exam_id: UUID,
        *,
        name: str | None = None,
        register_by: date | None = None,
        min_subjects: int | None = None,
        max_subjects: int | None = None,
        required_codes: list[str] | None = None,
        credits_needed: int | None = None,
        open_registration: bool | None = None,
    ) -> ExamView:
        """``open_registration`` false closes registration; true reopens it."""
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id, for_update=True)
            before = _exam_fields(exam)
            exam.update(
                name=name,
                register_by=register_by,
                min_subjects=min_subjects,
                max_subjects=max_subjects,
                required_codes=required_codes,
                credits_needed=credits_needed,
            )
            if open_registration is False:
                exam.close()
            elif open_registration is True:
                exam.reopen()
            await uow.external_exams.save_exam(exam)
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.exam_changed",
                    target_type="external_exam",
                    target_id=exam.id,
                    before=before,
                    after=_exam_fields(exam),
                )
            )
            entries = await uow.external_exams.entries(exam.id)
            body = await uow.external_exams.get_body(exam.body_id)
            await uow.commit()
        live = sum(1 for e in entries if e.status is EntryStatus.ENTERED)
        return self._exam_view(exam, body, live)

    async def detail(self, actor: Principal, exam_id: UUID) -> ExamDetail:
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            exam = await self._exam(uow, exam_id)
            body = await uow.external_exams.get_body(exam.body_id)
            entries = await uow.external_exams.entries(exam.id)
            results = await uow.external_exams.results([e.id for e in entries])
            subjects = await self._subjects(uow)
            names = await uow.users.school_names({e.student_id for e in entries})
        views = sorted(
            (
                self._entry_view(
                    exam, e, results.get(e.id, []), subjects, names.get(e.student_id, "")
                )
                for e in entries
            ),
            key=lambda v: (v.student_name.casefold(), str(v.student_id)),
        )
        live = [v for v in views if v.status == EntryStatus.ENTERED.value]
        return ExamDetail(
            exam=self._exam_view(exam, body, len(live)),
            entries=views,
            summary=_summary(live, subjects),
        )

    # ---- entries ---------------------------------------------------------------------------

    async def enter(
        self,
        actor: Principal,
        exam_id: UUID,
        *,
        student_id: UUID,
        subject_ids: list[UUID],
        candidate_no: str | None,
    ) -> EntryView:
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id)
            exam.ensure_open()
            await ensure_student_in_scope(uow, actor, student_id)
            chosen = await self._check_subjects(uow, exam, student_id, subject_ids)
            entry = ExamEntry.create(
                exam=exam,
                student_id=student_id,
                subject_ids=chosen,
                candidate_number=candidate_no,
                now=self._clock.now(),
            )
            await uow.external_exams.add_entry(entry)
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.candidate_entered",
                    target_type="external_exam",
                    target_id=exam.id,
                    student_id=str(student_id),
                    subjects=len(chosen),
                )
            )
            subjects = await self._subjects(uow)
            names = await uow.users.school_names({student_id})
            await uow.commit()
        return self._entry_view(exam, entry, [], subjects, names.get(student_id, ""))

    async def update_entry(
        self,
        actor: Principal,
        entry_id: UUID,
        *,
        subject_ids: list[UUID] | None,
        candidate_no: str | None,
        clear_candidate_number: bool,
        withdraw: bool,
    ) -> EntryView:
        self._require(actor)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            entry = await uow.external_exams.get_entry(entry_id, for_update=True)
            if entry is None:
                raise NotFound("Entry not found.")
            await ensure_student_in_scope(uow, actor, entry.student_id)
            exam = await self._exam(uow, entry.exam_id)
            changed: list[str] = []
            if subject_ids is not None:
                chosen = await self._check_subjects(uow, exam, entry.student_id, subject_ids)
                entry.change_subjects(exam, chosen)
                changed.append("subjects")
            if candidate_no is not None or clear_candidate_number:
                entry.set_candidate_number(None if clear_candidate_number else candidate_no)
                changed.append("candidate_number")
            if withdraw:
                entry.withdraw(exam)
                changed.append("withdrawn")
            await uow.external_exams.save_entry(entry)
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.entry_changed",
                    target_type="external_exam",
                    target_id=exam.id,
                    student_id=str(entry.student_id),
                    fields=changed,
                )
            )
            results = (await uow.external_exams.results([entry.id])).get(entry.id, [])
            subjects = await self._subjects(uow)
            names = await uow.users.school_names({entry.student_id})
            await uow.commit()
        return self._entry_view(exam, entry, results, subjects, names.get(entry.student_id, ""))

    # ---- results ---------------------------------------------------------------------------

    async def import_results(self, actor: Principal, exam_id: UUID, rows: list[ResultRow]) -> int:
        """Record results by candidate number and subject code. Any bad row rejects the whole
        import, with the row number, so a half-loaded result sheet never shows."""
        self._require(actor)
        if not rows or len(rows) > MAX_IMPORT:
            raise ValidationFailed(
                f"Send 1 to {MAX_IMPORT} results at a time.", details={"field": "rows"}
            )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            exam = await self._exam(uow, exam_id)
            subjects = await self._subjects(uow)
            by_number: dict[str, ExamEntry] = {}
            for e in await uow.external_exams.entries(exam.id):
                if e.candidate_number and e.status is EntryStatus.ENTERED:
                    by_number[e.candidate_number] = e
            staged: dict[UUID, dict[UUID, SubjectResult]] = {}
            for i, row in enumerate(rows, start=1):
                number = candidate_number(row.candidate_number) or ""
                entry = by_number.get(number)
                if entry is None:
                    raise ValidationFailed(
                        f"Row {i}: no candidate {number or '(blank)'} in this exam.",
                        code="candidate_unknown",
                        details={"row": i},
                    )
                code = row.subject_code.strip().upper()
                subject_id = next(
                    (
                        sid
                        for sid in entry.subject_ids
                        if subjects.get(sid, None) and subjects[sid].code == code
                    ),
                    None,
                )
                if subject_id is None:
                    raise ValidationFailed(
                        f"Row {i}: candidate {number} wasn't entered for {code}.",
                        code="subject_not_entered",
                        details={"row": i},
                    )
                try:
                    grade = check_result(exam.grading, row.grade)
                except ValidationFailed as exc:
                    raise ValidationFailed(
                        f"Row {i}: {exc}", code="grade_unknown", details={"row": i}
                    ) from exc
                staged.setdefault(entry.id, {})[subject_id] = SubjectResult(subject_id, grade)
            now = self._clock.now()
            for entry_id, results in staged.items():
                await uow.external_exams.save_results(
                    entry_id, list(results.values()), by=actor.user_id, now=now
                )
            count = sum(len(r) for r in staged.values())
            uow.audit(
                audit.by(
                    actor,
                    "external_exams.results_recorded",
                    target_type="external_exam",
                    target_id=exam.id,
                    results=count,
                    candidates=len(staged),
                )
            )
            await uow.commit()
        return count

    # ---- a student's own --------------------------------------------------------------------

    async def of_student(self, actor: Principal, student_id: UUID) -> list[StudentExamView]:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            if actor.user_id != student_id:
                guardian = SchoolRole.PARENT.value in actor.roles and (
                    await uow.guardians.is_guardian(actor.user_id, student_id)
                )
                if not guardian:
                    if not actor.permissions.allows(MANAGE):
                        raise PermissionDenied("You can only see your own exams.")
                    await ensure_student_in_scope(uow, actor, student_id)
            entries = await uow.external_exams.entries_of(student_id)
            results = await uow.external_exams.results([e.id for e in entries])
            subjects = await self._subjects(uow)
            bodies = {b.id: b for b in await uow.external_exams.bodies()}
            exams = {e.exam_id: await self._exam(uow, e.exam_id) for e in entries}
            names = await uow.users.school_names({student_id})
        out = []
        for entry in entries:
            if entry.status is not EntryStatus.ENTERED:
                continue
            exam = exams[entry.exam_id]
            out.append(
                StudentExamView(
                    exam=self._exam_view(exam, bodies.get(exam.body_id), 0),
                    entry=self._entry_view(
                        exam, entry, results.get(entry.id, []), subjects, names.get(student_id, "")
                    ),
                )
            )
        return out


def _summary(live: list[EntryView], subjects: dict[UUID, Subject]) -> ExamSummary:
    with_results = [v for v in live if v.results]
    meeting = sum(1 for v in with_results if v.meets_target)
    per: dict[UUID, list[int]] = {}
    for v in with_results:
        for r in v.results:
            counts = per.setdefault(r.subject_id, [0, 0])
            counts[0] += 1
            counts[1] += int(r.credit)
    rate = None
    if with_results:
        rate = f"{meeting * 100 / len(with_results):.1f}"
    return ExamSummary(
        candidates=len(live),
        with_results=len(with_results),
        meeting_target=meeting,
        target_rate=rate,
        subjects=sorted(
            (
                SubjectSummary(
                    subject_code=subjects[sid].code if sid in subjects else "",
                    subject_name=subjects[sid].name if sid in subjects else "",
                    sat=sat,
                    credits=credits,
                )
                for sid, (sat, credits) in per.items()
            ),
            key=lambda s: s.subject_code,
        ),
    )


__all__ = ["ExternalExams", "ResultRow"]
