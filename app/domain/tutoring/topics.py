"""What a learner is studying: a grade, a subject and a topic, cleaned and keyed.

The key is the same for every school, so one set of video picks serves every learner who
studies "JSS 2 / Mathematics / Simultaneous equations".
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from app.domain.shared.errors import ValidationFailed

_SPACES = re.compile(r"\s+")
#: "JSS 1A", "Primary 4 Gold", "P3", "SS2 Science": the arm after the grade is dropped.
_GRADE = re.compile(
    r"^(?P<stage>nursery|kindergarten|kg|reception|primary|pry|pri|basic|grade|year"
    r"|jss|js|sss|ss|p|n)\.?\s*(?P<num>\d{1,2})(?!\d)",
    re.IGNORECASE,
)
_STAGE_NAMES = {
    "nursery": "Nursery",
    "kg": "KG",
    "kindergarten": "KG",
    "reception": "Reception",
    "primary": "Primary",
    "pry": "Primary",
    "pri": "Primary",
    "p": "Primary",
    "n": "Nursery",
    "basic": "Basic",
    "grade": "Grade",
    "year": "Year",
    "jss": "JSS",
    "js": "JSS",
    "sss": "SS",
    "ss": "SS",
}


def clean(value: str, *, limit: int, field_name: str) -> str:
    text = _SPACES.sub(" ", value or "").strip()
    if not text:
        raise ValidationFailed("This can't be empty.", details={"field": field_name})
    if len(text) > limit:
        raise ValidationFailed(f"Keep this to {limit} characters.", details={"field": field_name})
    return text


def grade_of(class_name: str) -> str:
    """The grade a class teaches, without its arm: "JSS 1A" -> "JSS 1". Unknown names pass."""
    name = _SPACES.sub(" ", class_name or "").strip()
    m = _GRADE.match(name)
    if m is None:
        return name[:40] or "Unknown"
    return f"{_STAGE_NAMES[m.group('stage').lower()]} {int(m.group('num'))}"


@dataclass(frozen=True, slots=True)
class TopicRef:
    grade: str
    subject: str
    topic: str

    @classmethod
    def of(cls, *, grade: str, subject: str, topic: str) -> TopicRef:
        return cls(
            grade=clean(grade, limit=40, field_name="grade"),
            subject=clean(subject, limit=80, field_name="subject"),
            topic=clean(topic, limit=160, field_name="topic"),
        )

    @property
    def key(self) -> str:
        """Stable across schools and letter case: a hex digest of the cleaned parts."""
        raw = "|".join(p.casefold() for p in (self.grade, self.subject, self.topic))
        return hashlib.sha256(raw.encode()).hexdigest()

    @property
    def subject_key(self) -> str:
        return self.subject.casefold()

    @property
    def topic_key(self) -> str:
        return self.topic.casefold()
