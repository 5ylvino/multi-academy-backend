"""Report cards from the old system, frozen in the same shape as cards released here.

The old system kept, per student and term, a list of subject records (CA, exam, total, grade).
Positions and class figures are worked out across the class's imported cards, the way this
system works them out at release, so an old term reads like any other in a student's history
and counts towards the session's cumulative results and promotion. Nothing is invented: a part
the old system didn't record is left out, and the grading scale (unknown) is left empty.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from app.domain.assessment.results import rank, round2
from app.domain.migration.mapping import Unmappable

#: The old system's two score parts, under the codes and names used on imported cards.
COMPONENTS = (
    {"code": "ca", "name": "Continuous assessment", "max_score": None},
    {"code": "exam", "name": "Examination", "max_score": None},
)
MAX_SCORE = Decimal(1000)


@dataclass(frozen=True, slots=True)
class OldSubjectScore:
    subject_id: UUID
    subject_name: str
    ca: Decimal | None
    exam: Decimal | None
    total: Decimal
    grade: str
    remark: str


@dataclass(frozen=True, slots=True)
class CardInput:
    student_id: UUID
    student_name: str
    subjects: list[OldSubjectScore]
    attendance: dict[str, int]


@dataclass(frozen=True, slots=True)
class CardContext:
    """What every card of one class and term shares."""

    class_id: UUID
    class_name: str
    grade_level: str
    class_teacher: str | None
    term_id: UUID
    term_name: str
    term_number: int
    session_name: str
    starts_on: date
    ends_on: date
    next_term_starts_on: date | None


def _score(raw: Any, what: str) -> Decimal | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise Unmappable(f"{what} {raw!r} is not a number") from exc
    if not value.is_finite() or value < 0 or value > MAX_SCORE:
        raise Unmappable(f"{what} {raw!r} is out of range")
    return round2(value)


def subject_scores(
    raw: str | None, subject_for: dict[str, tuple[UUID, str]], fallback_id: Any
) -> list[OldSubjectScore]:
    """Parse the old JSON subject records.

    ``subject_for`` maps an old subject id to the new subject (id, name). A record whose subject
    wasn't brought over keeps its old name under a stable stand-in id from ``fallback_id(name)``.
    """
    try:
        records = json.loads(raw or "[]")
    except json.JSONDecodeError as exc:
        raise Unmappable("the subject records are not readable") from exc
    if not isinstance(records, list):
        raise Unmappable("the subject records are not a list")
    out: list[OldSubjectScore] = []
    seen: set[UUID] = set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        old_id = str(rec.get("subjectId") or "")
        name = str(rec.get("subject") or rec.get("subjectName") or "").strip()
        if old_id in subject_for:
            subject_id, known_name = subject_for[old_id]
            name = name or known_name
        elif name:
            subject_id = fallback_id(name)
        else:
            continue
        if subject_id in seen:
            continue
        ca = _score(rec.get("caScore"), f"{name} CA")
        exam = _score(rec.get("examScore"), f"{name} exam")
        total = _score(rec.get("totalScore"), f"{name} total")
        if total is None:
            if ca is None and exam is None:
                continue  # never scored
            total = (ca or Decimal(0)) + (exam or Decimal(0))
        grade = str(rec.get("grade_title") or rec.get("grade") or "").strip()[:8]
        remark = str(rec.get("grade_name") or rec.get("remark") or "").strip()[:60]
        seen.add(subject_id)
        out.append(
            OldSubjectScore(
                subject_id=subject_id,
                subject_name=name[:160],
                ca=ca,
                exam=exam,
                total=total,
                grade=grade,
                remark=remark,
            )
        )
    return out


def build_cards(ctx: CardContext, students: list[CardInput]) -> dict[UUID, dict[str, Any]]:
    """The stored card for each student of one class and term, by student id."""
    by_subject: dict[UUID, dict[UUID, Decimal]] = {}
    for s in students:
        for line in s.subjects:
            by_subject.setdefault(line.subject_id, {})[s.student_id] = line.total
    subject_rank = {sid: rank(totals) for sid, totals in by_subject.items()}
    subject_stats = {
        sid: (round2(sum(t.values(), Decimal(0)) / len(t)), max(t.values()), min(t.values()))
        for sid, t in by_subject.items()
    }
    averages = {
        s.student_id: round2(sum((x.total for x in s.subjects), Decimal(0)) / len(s.subjects))
        for s in students
        if s.subjects
    }
    positions = rank(averages)
    class_average = round2(sum(averages.values(), Decimal(0)) / len(averages)) if averages else None
    cards: dict[UUID, dict[str, Any]] = {}
    for s in students:
        lines: list[dict[str, Any]] = []
        for x in sorted(s.subjects, key=lambda x: x.subject_name.casefold()):
            avg, high, low = subject_stats[x.subject_id]
            parts = {code: str(v) for code, v in (("ca", x.ca), ("exam", x.exam)) if v is not None}
            lines.append(
                {
                    "subject_id": str(x.subject_id),
                    "subject_name": x.subject_name,
                    "parts": parts,
                    "total": str(x.total),
                    "earlier_totals": [],
                    "cumulative": None,
                    "grade": x.grade,
                    "remark": x.remark,
                    "position": subject_rank[x.subject_id][s.student_id],
                    "out_of": len(by_subject[x.subject_id]),
                    "class_average": str(avg),
                    "highest": str(high),
                    "lowest": str(low),
                }
            )
        average = averages.get(s.student_id)
        cards[s.student_id] = {
            "student": {"id": str(s.student_id), "name": s.student_name},
            "class": {
                "id": str(ctx.class_id),
                "name": ctx.class_name,
                "grade_level": ctx.grade_level,
                "class_teacher": ctx.class_teacher,
            },
            "term": {
                "id": str(ctx.term_id),
                "name": ctx.term_name,
                "number": ctx.term_number,
                "session_name": ctx.session_name,
                "starts_on": ctx.starts_on.isoformat(),
                "ends_on": ctx.ends_on.isoformat(),
            },
            "components": [dict(c) for c in COMPONENTS],
            "subjects": lines,
            "total": str(sum((x.total for x in s.subjects), Decimal(0))),
            "average": None if average is None else str(average),
            "grade": None,
            "remark": None,
            "position": positions.get(s.student_id),
            "out_of": len(averages),
            "class_average": None if class_average is None else str(class_average),
            "attendance": s.attendance,
            "comments": {"class_teacher": None, "head": None},
            "next_term_starts_on": (
                ctx.next_term_starts_on.isoformat() if ctx.next_term_starts_on else None
            ),
            "scale": [],
            "imported": True,
        }
    return cards
