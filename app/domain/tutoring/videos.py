"""Video picks for a topic: a short, ordered list with notes on how to use each one.

Candidates come from a video search; the tutor model chooses among them and writes the notes.
A pick must be one of the candidates, so a model can never invent a video.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.shared.errors import ValidationFailed
from app.domain.tutoring.topics import TopicRef

MIN_PICKS = 2
MAX_PICKS = 5
FRESH_FOR = timedelta(days=30)
#: When no video could be found, try again sooner.
EMPTY_FRESH_FOR = timedelta(days=1)
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class Purpose(StrEnum):
    START_HERE = "start_here"
    GO_DEEPER = "go_deeper"
    WORKED_EXAMPLES = "worked_examples"
    EXAM_PRACTICE = "exam_practice"
    QUICK_REVISION = "quick_revision"


@dataclass(frozen=True, slots=True)
class Candidate:
    """One search result, before the model has looked at it."""

    video_id: str
    title: str
    channel: str
    description: str = ""
    duration_seconds: int | None = None
    view_count: int | None = None
    published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class VideoPick:
    video_id: str
    title: str
    channel: str
    duration_seconds: int | None
    purpose: Purpose
    how_to_use: str
    focus_on: tuple[str, ...] = ()

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"


@dataclass(kw_only=True)
class VideoGuide:
    topic: TopicRef
    intro: str
    picks: list[VideoPick]
    #: Phrases to search for when no video could be checked (search not set up or no results).
    search_phrases: list[str] = field(default_factory=list)
    model: str
    generated_at: datetime
    expires_at: datetime

    def fresh(self, now: datetime) -> bool:
        return now < self.expires_at


def check_picks(picks: list[VideoPick], candidates: list[Candidate]) -> list[VideoPick]:
    """Keep the model's picks honest: real candidates, no repeats, at most five, in order."""
    known = {c.video_id for c in candidates}
    seen: set[str] = set()
    out: list[VideoPick] = []
    for p in picks:
        if p.video_id in seen or p.video_id not in known or not _YOUTUBE_ID.match(p.video_id):
            continue
        if not p.how_to_use.strip():
            continue
        seen.add(p.video_id)
        out.append(p)
        if len(out) == MAX_PICKS:
            break
    if candidates and len(out) < min(MIN_PICKS, len(candidates)):
        raise ValidationFailed("The tutor didn't choose enough videos.")
    return out


def search_query(topic: TopicRef, *, exam: str | None) -> str:
    """What to search for: the topic, the subject and the grade, plus the exam for older years."""
    parts = [topic.topic, topic.subject, topic.grade]
    if exam:
        parts.append(exam)
    return " ".join(parts)[:200]
