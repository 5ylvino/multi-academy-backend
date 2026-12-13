"""Push notifications to the mobile app.

A phone registers its Expo push token for the signed-in person (``PushDevice``). Every inbox
notice and every announcement that reaches its audience is then also sent to that person's phones.
The registration belongs to the sign-in it was made with: once that session ends (sign out,
password change, a lost phone signed out by the school), the phone gets nothing more, even if the
app never had the chance to unregister.

The lock screen is public. Notices about health and safeguarding show a neutral line there, and a
message notice never shows what was written: the details are in the app, behind sign-in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.shared.errors import ValidationFailed
from app.domain.shared.events import DomainEvent
from app.domain.shared.ids import new_id

#: Expo push tokens: ``ExponentPushToken[...]`` (the long-standing form) or ``ExpoPushToken[...]``.
_TOKEN = re.compile(r"^(?:ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_-]{10,200}\]$")
_APP_VERSION = re.compile(r"^[0-9A-Za-z.+_-]{1,32}$")
_LOCALE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

#: Notices whose wording must not appear on a lock screen.
PRIVATE_LINK_TYPES = frozenset({"clinic_visit", "safeguarding_concern"})
#: Notifications this old when the worker reaches them are not pushed (a stale buzz confuses).
MAX_PUSH_AGE_HOURS = 24


class PushPlatform(StrEnum):
    IOS = "ios"
    ANDROID = "android"


def push_token(value: str) -> str:
    token = (value or "").strip()
    if not _TOKEN.match(token):
        raise ValidationFailed("This is not a push token from the app.", code="push_token_invalid")
    return token


def _optional(value: str | None, pattern: re.Pattern[str], field: str) -> str | None:
    if value is None or not value.strip():
        return None
    v = value.strip()
    if not pattern.match(v):
        raise ValidationFailed(f"{field} is not valid.", details={"field": field})
    return v


@dataclass(frozen=True, slots=True)
class PushDevice:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    session_family: UUID
    token: str
    platform: PushPlatform
    app_version: str | None
    locale: str | None
    created_at: datetime
    last_seen_at: datetime

    @classmethod
    def register(
        cls,
        *,
        tenant_id: UUID,
        user_id: UUID,
        session_family: UUID,
        token: str,
        platform: str,
        app_version: str | None,
        locale: str | None,
        now: datetime,
    ) -> PushDevice:
        try:
            kind = PushPlatform(platform)
        except ValueError:
            raise ValidationFailed(
                "Platform must be ios or android.", details={"field": "platform"}
            ) from None
        return cls(
            id=new_id(),
            tenant_id=tenant_id,
            user_id=user_id,
            session_family=session_family,
            token=push_token(token),
            platform=kind,
            app_version=_optional(app_version, _APP_VERSION, "app_version"),
            locale=_optional(locale, _LOCALE, "locale"),
            created_at=now,
            last_seen_at=now,
        )


@dataclass(frozen=True, slots=True)
class PushContent:
    """What a phone shows. ``link_type`` and ``link_id`` let the app open the right screen."""

    title: str
    body: str
    link_type: str | None = None
    link_id: UUID | None = None
    urgent: bool = False


def for_lock_screen(notification: Notification, school: str) -> PushContent:
    """The notice as a phone may show it without anyone signing in."""
    content = PushContent(
        title=notification.title,
        body=notification.body,
        link_type=notification.link_type,
        link_id=notification.link_id,
    )
    if notification.link_type in PRIVATE_LINK_TYPES:
        return replace(
            content,
            title=f"Message from {school}" if school else "Message from school",
            body="You have a new notice. Open the app to read it.",
            urgent=notification.link_type == "safeguarding_concern",
        )
    if notification.kind is NotificationKind.MESSAGE:
        return replace(content, body="Open the app to read it.")
    if notification.kind is NotificationKind.PAYSLIP:
        return replace(content, body="Open the app to see it.")
    return content


def announcement_push(
    *, announcement_id: UUID, title: str, school: str, urgent: bool
) -> PushContent:
    """An announcement shows its title only; the body may be long and is read in the app."""
    head = f"{'URGENT: ' if urgent else ''}{school}" if school else "School notice"
    return PushContent(
        title=head[:160],
        body=title[:180],
        link_type="announcement",
        link_id=announcement_id,
        urgent=urgent,
    )


@dataclass(frozen=True, kw_only=True)
class PeopleNotified(DomainEvent):
    """Inbox notices were added in a transaction; the worker pushes them to phones. Carries ids
    only: the worker reads the notices themselves, so their wording never sits in the outbox."""

    name: ClassVar[str] = "communication.notified"
    notification_ids: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class AnnouncementLive(DomainEvent):
    """An announcement reached its publish time (claimed once by the worker's sweep)."""

    name: ClassVar[str] = "communication.announcement_live"
    announcement_id: UUID
