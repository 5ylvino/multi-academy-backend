"""Stand-ins for the tutor model and video search, scripted and recording every call."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.domain.shared.errors import ProviderUnavailable
from app.domain.tutoring.videos import Candidate
from app.use_cases.shared.ports import ChatTurn, ModelReply, StructuredReply

VIDEO_IDS = ["aaaaaaaaaa1", "bbbbbbbbbb2", "cccccccccc3", "dddddddddd4"]


@dataclass
class FakeTutorModel:
    name: str = "fake-tutor"
    replies: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False
    decline: bool = False
    delay: float = 0.0
    #: The index of the right choice in generated questions.
    answer_index: int = 1

    async def reply(
        self, *, system: str, conversation: list[ChatTurn], max_tokens: int
    ) -> ModelReply:
        self.calls.append({"kind": "reply", "system": system, "conversation": conversation})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise ProviderUnavailable("The tutor can't answer right now.")
        if self.decline:
            return ModelReply("Let's get back to the topic.", self.name, 50, 10, declined=True)
        text = self.replies.pop(0) if self.replies else f"Tutor reply to: {conversation[-1].text}"
        return ModelReply(text, self.name, 120, 40)

    async def structured(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> StructuredReply:
        self.calls.append({"kind": "structured", "system": system, "prompt": prompt})
        if self.fail:
            raise ProviderUnavailable("The tutor can't answer right now.")
        props = schema["properties"]
        if "stem" in props:
            n = sum(1 for c in self.calls if c["kind"] == "structured" and "stem" in c["prompt"])
            data: dict[str, Any] = {
                "stem": f"Question {len(self.calls)}{n}: what is 2 + 2?",
                "choices": ["3", "4", "5", "22"],
                "answer_index": self.answer_index,
                "explanation": "Two and two make four.",
            }
        elif "comments" in props:
            keys = re.findall(r'"(s\d+)": \{', prompt)
            data = {
                "comments": [
                    {"key": k, "comment": f"  Draft   comment for {k}. Keep going. "} for k in keys
                ]
                # Unknown keys and over-long text are dropped by the use case.
                + [{"key": "s999", "comment": "Nobody"}, {"key": keys[0], "comment": "x" * 501}]
            }
        elif "picks" in props:
            ids = props["picks"]["items"]["properties"]["video_id"]["enum"]
            data = {
                "intro": "Watch the first video, then try the examples.",
                "picks": [
                    {
                        "video_id": vid,
                        "purpose": "start_here" if i == 0 else "worked_examples",
                        "how_to_use": f"Watch video {i + 1} and pause at each example.",
                        "focus_on": ["The method", "Checking answers"],
                    }
                    # The model also "invents" an id; the use case must drop it.
                    for i, vid in enumerate([*ids[:3], "zzzzzzzzzz9"])
                ],
            }
        else:
            data = {
                "intro": "Pick a short video from a teaching channel.",
                "search_phrases": ["topic for beginners", "topic worked examples", "topic exam"],
            }
        return StructuredReply(data, self.name, 300, 200)


@dataclass
class FakeVideoSearch:
    queries: list[str] = field(default_factory=list)
    empty: bool = False

    async def search(self, query: str, *, limit: int) -> list[Candidate]:
        self.queries.append(query)
        if self.empty:
            return []
        return [
            Candidate(
                video_id=vid,
                title=f"Lesson {i + 1}",
                channel="Teach Channel",
                description="A clear lesson.",
                duration_seconds=600 + i * 60,
                view_count=1000 * (i + 1),
                published_at=datetime(2025, 1, 1, tzinfo=UTC),
            )
            for i, vid in enumerate(VIDEO_IDS)
        ]
