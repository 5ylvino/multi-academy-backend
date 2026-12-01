"""Video picks for a topic, with notes on how to use each one.

Picks are shared by every school (keyed by grade, subject and topic) and kept for 30 days, so a
popular topic costs one search and one model call a month, not one per learner. If search finds
nothing, the learner gets search phrases instead, and we try again the next day. If the model is
down, a stale guide is better than none.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import structlog

from app.domain.shared.errors import ProviderUnavailable, ValidationFailed
from app.domain.tutoring.topics import TopicRef
from app.domain.tutoring.videos import (
    EMPTY_FRESH_FOR,
    FRESH_FOR,
    Purpose,
    VideoGuide,
    VideoPick,
    check_picks,
    search_query,
)
from app.use_cases.shared.ports import Clock, Scope, TutorModel, UnitOfWorkFactory, VideoSearch
from app.use_cases.shared.principal import Principal
from app.use_cases.tutoring import prompts
from app.use_cases.tutoring.learners import learner_context, learner_for

_log = structlog.get_logger(__name__)

CANDIDATES = 15


@dataclass(frozen=True, slots=True)
class PickView:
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


@dataclass(frozen=True, slots=True)
class GuideView:
    grade: str
    subject: str
    topic: str
    intro: str
    picks: list[PickView]
    search_phrases: list[str]
    generated_at: str


def guide_view(g: VideoGuide) -> GuideView:
    return GuideView(
        grade=g.topic.grade,
        subject=g.topic.subject,
        topic=g.topic.topic,
        intro=g.intro,
        picks=[
            PickView(
                video_id=p.video_id,
                title=p.title,
                channel=p.channel,
                url=p.url,
                embed_url=f"https://www.youtube-nocookie.com/embed/{p.video_id}",
                thumbnail_url=f"https://i.ytimg.com/vi/{p.video_id}/hqdefault.jpg",
                duration_seconds=p.duration_seconds,
                purpose=p.purpose.value,
                how_to_use=p.how_to_use,
                focus_on=list(p.focus_on),
            )
            for p in g.picks
        ],
        search_phrases=g.search_phrases,
        generated_at=g.generated_at.isoformat(),
    )


class VideoGuides:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        model: TutorModel,
        search: VideoSearch,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._model = model
        self._search = search

    async def for_learner(
        self, actor: Principal, *, learner_id: UUID | None, subject_id: UUID, topic: str
    ) -> GuideView:
        tenant = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant), read_only=True) as uow:
            settings = await uow.tutoring.settings()
            learner = await learner_context(
                uow, await learner_for(uow, actor, learner_id, settings)
            )
        subject = learner.subjects.get(subject_id)
        if subject is None:
            raise ValidationFailed(
                "Choose one of your class's subjects.", details={"field": "subject_id"}
            )
        ref = TopicRef.of(grade=learner.grade, subject=subject, topic=topic)
        return guide_view(await self.guide(tenant, ref))

    async def guide(self, tenant_id: UUID, ref: TopicRef) -> VideoGuide:
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            stored = await uow.video_guides.get(ref.key)
        now = self._clock.now()
        if stored is not None and stored.fresh(now):
            return stored
        try:
            built = await self._build(ref)
        except ProviderUnavailable:
            if stored is not None:
                return stored
            raise
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            await uow.video_guides.save(built, now=now)
            # audit: not needed. Shared public content (videos for a topic); no school data.
            await uow.commit()
        return built

    async def _build(self, ref: TopicRef) -> VideoGuide:
        exam = prompts.exam_for(ref.grade)
        candidates = await self._search.search(search_query(ref, exam=exam), limit=CANDIDATES)
        now = self._clock.now()
        if candidates:
            reply = await self._model.structured(
                system=prompts.GUIDE_SYSTEM,
                prompt=prompts.guide_prompt(topic=ref, exam=exam, candidates=candidates),
                schema=prompts.guide_schema([c.video_id for c in candidates]),
                max_tokens=6000,
            )
            by_id = {c.video_id: c for c in candidates}
            raw = reply.data.get("picks")
            picks: list[VideoPick] = []
            for item in raw if isinstance(raw, list) else []:
                if not isinstance(item, dict):
                    continue
                c = by_id.get(str(item.get("video_id", "")))
                if c is None:
                    continue
                try:
                    purpose = Purpose(str(item.get("purpose")))
                except ValueError:
                    purpose = Purpose.GO_DEEPER
                focus = item.get("focus_on")
                picks.append(
                    VideoPick(
                        video_id=c.video_id,
                        title=c.title,
                        channel=c.channel,
                        duration_seconds=c.duration_seconds,
                        purpose=purpose,
                        how_to_use=str(item.get("how_to_use", "")).strip()[:600],
                        focus_on=tuple(
                            str(f).strip()[:160] for f in (focus if isinstance(focus, list) else [])
                        )[:3],
                    )
                )
            try:
                picks = check_picks(picks, candidates)
            except ValidationFailed as exc:
                _log.warning("video_guide_rejected", topic_key=ref.key)
                raise ProviderUnavailable("We couldn't choose videos just now.") from exc
            if picks:
                return VideoGuide(
                    topic=ref,
                    intro=str(reply.data.get("intro", "")).strip()[:600],
                    picks=picks,
                    model=reply.model,
                    generated_at=now,
                    expires_at=now + FRESH_FOR,
                )
        reply = await self._model.structured(
            system=prompts.GUIDE_SYSTEM,
            prompt=prompts.phrases_prompt(topic=ref, exam=exam),
            schema=prompts.PHRASES_SCHEMA,
            max_tokens=2000,
        )
        phrases = reply.data.get("search_phrases")
        return VideoGuide(
            topic=ref,
            intro=str(reply.data.get("intro", "")).strip()[:600],
            picks=[],
            search_phrases=[
                str(p).strip()[:120] for p in (phrases if isinstance(phrases, list) else [])
            ][:3],
            model=reply.model,
            generated_at=now,
            expires_at=now + EMPTY_FRESH_FOR,
        )
