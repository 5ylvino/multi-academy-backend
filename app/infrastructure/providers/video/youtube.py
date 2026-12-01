"""Video search on the YouTube Data API v3 (https://developers.google.com/youtube/v3).

Two calls per search: ``search.list`` for candidates (strict safe search, embeddable videos,
English, the platform's region), then ``videos.list`` for length, views and status. Only public,
embeddable videos between 1 and 60 minutes are kept: shorts teach too little and very long
streams are rarely watched through.

Search is best effort: any failure returns no candidates (the tutor then suggests search phrases
instead) and is logged without the request URL, which carries the API key.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import httpx
import structlog

from app.domain.tutoring.videos import Candidate

_log = structlog.get_logger(__name__)

BASE_URL = "https://www.googleapis.com/youtube/v3"
MIN_SECONDS = 60
MAX_SECONDS = 60 * 60
_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def parse_duration(value: str) -> int | None:
    m = _DURATION.match(value or "")
    if not m or not any(m.groups()):
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in m.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _published(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


class YouTubeSearch:
    def __init__(
        self,
        *,
        api_key: str,
        region: str = "NG",
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = api_key
        self._region = region
        self._base = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            headers={"User-Agent": "masms-platform-api"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, str]) -> dict[str, Any] | None:
        try:
            r = await self._client.get(f"{self._base}/{path}", params={**params, "key": self._key})
        except httpx.HTTPError as exc:
            _log.warning("video_search_unreachable", path=path, error=type(exc).__name__)
            return None
        if r.status_code != 200:
            _log.warning("video_search_failed", path=path, status=r.status_code)
            return None
        try:
            body = r.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    async def search(self, query: str, *, limit: int) -> list[Candidate]:
        found = await self._get(
            "search",
            {
                "part": "snippet",
                "type": "video",
                "q": query,
                "maxResults": str(max(1, min(limit, 25))),
                "safeSearch": "strict",
                "videoEmbeddable": "true",
                "relevanceLanguage": "en",
                "regionCode": self._region,
            },
        )
        if not found:
            return []
        snippets: dict[str, dict[str, Any]] = {}
        for item in found.get("items", []):
            vid = (item.get("id") or {}).get("videoId")
            if isinstance(vid, str) and vid not in snippets:
                snippets[vid] = item.get("snippet") or {}
        if not snippets:
            return []
        details = await self._get(
            "videos", {"part": "contentDetails,statistics,status", "id": ",".join(snippets)}
        )
        if not details:
            return []
        out: list[Candidate] = []
        for item in details.get("items", []):
            vid = item.get("id")
            status = item.get("status") or {}
            if vid not in snippets or not status.get("embeddable", False):
                continue
            if status.get("privacyStatus") != "public":
                continue
            seconds = parse_duration((item.get("contentDetails") or {}).get("duration", ""))
            if seconds is None or not MIN_SECONDS <= seconds <= MAX_SECONDS:
                continue
            snip = snippets[vid]
            views = (item.get("statistics") or {}).get("viewCount")
            out.append(
                Candidate(
                    video_id=vid,
                    title=str(snip.get("title", ""))[:200],
                    channel=str(snip.get("channelTitle", ""))[:120],
                    description=str(snip.get("description", ""))[:500],
                    duration_seconds=seconds,
                    view_count=int(str(views)) if str(views or "").isdigit() else None,
                    published_at=_published(snip.get("publishedAt")),
                )
            )
        return out


class NoVideoSearch:
    """Search not set up: no candidates, so the tutor suggests what to search for instead."""

    async def search(self, query: str, *, limit: int) -> list[Candidate]:
        return []
