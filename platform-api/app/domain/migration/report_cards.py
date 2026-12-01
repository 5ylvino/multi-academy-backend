"""Report cards from the old system, read into subject scores.

The old system kept, per student and term, a list of subject records (CA, exam, total, grade).
They come over as historical records on each student's academic record, linked to the term and
subjects here so a mid-session move keeps the cumulative average whole. Live report cards are
only ever ones this system computed and released. Nothing is invented: a score the old system
didn't record is left out.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from app.domain.assessment.results import round2
from app.domain.migration.mapping import Unmappable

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
