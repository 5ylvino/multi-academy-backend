"""Communication persistence, scoped to the current school."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.communication.announcements import Announcement, Audience
from app.domain.communication.conversations import Conversation, Message
from app.domain.communication.inbox import Notification
from app.domain.communication.push import PushDevice
from app.domain.shared.value_objects import Page


@dataclass(frozen=True, slots=True)
class FeedItem:
    announcement: Announcement
    read_at: datetime | None


@dataclass(frozen=True, slots=True)
class ManagedAnnouncement:
    announcement: Announcement
    reads: int


@dataclass(frozen=True, slots=True)
class Contact:
    user_id: UUID
    email: str
    full_name: str


@dataclass(frozen=True, slots=True)
class ConversationSummary:
    conversation: Conversation
    unread: int
    last_message: Message | None


@dataclass(frozen=True, slots=True)
class Reader:
    """Who the feed is for: their roles and the classes they belong to (as a student, through
    a child, or by teaching it)."""

    user_id: UUID
    roles: frozenset[str]
    class_ids: frozenset[UUID]


class CommunicationRepository(Protocol):
    # announcements
    async def add_announcement(self, announcement: Announcement) -> None: ...

    async def get_announcement(
        self, announcement_id: UUID, *, for_update: bool = False
    ) -> Announcement | None: ...

    async def save_announcement(self, announcement: Announcement) -> None: ...

    async def feed(
        self, reader: Reader, *, now: datetime, pinned: bool, cursor: str | None, limit: int
    ) -> Page[FeedItem]:
        """Live announcements the reader is in the audience of, newest first."""
        ...

    async def unread_announcements(self, reader: Reader, *, now: datetime) -> int: ...

    async def mark_announcement_read(
        self, announcement_id: UUID, user_id: UUID, *, now: datetime
    ) -> bool:
        """True the first time; later calls change nothing."""
        ...

    async def managed(
        self,
        *,
        state: str | None,
        now: datetime,
        cursor: str | None,
        limit: int,
        within_classes: frozenset[UUID] | None = None,
        author_id: UUID | None = None,
    ) -> Page[ManagedAnnouncement]:
        """With `within_classes`, only announcements limited to those classes, plus the
        ones `author_id` wrote."""
        ...

    async def audience_user_ids(self, audience: Audience, *, session_id: UUID | None) -> list[UUID]:
        """Active people in the audience, with or without an email address (for push)."""
        ...

    async def audience_contacts(
        self, audience: Audience, *, session_id: UUID | None
    ) -> list[Contact]:
        """Active people in the audience, for urgent emails. Class filters use the given
        academic session's enrolments and teaching assignments."""
        ...

    # conversations
    async def add_conversation(self, conversation: Conversation) -> None: ...

    async def get_conversation(
        self, conversation_id: UUID, *, for_update: bool = False
    ) -> Conversation | None: ...

    async def save_conversation(self, conversation: Conversation) -> None:
        """Store the header and append ``new_messages``."""
        ...

    async def messages(
        self, conversation_id: UUID, *, before: str | None, limit: int
    ) -> Page[Message]:
        """Newest first; ``next_cursor`` pages back in time."""
        ...

    async def conversations_of(
        self, user_id: UUID, *, cursor: str | None, limit: int
    ) -> Page[ConversationSummary]: ...

    async def mark_conversation_read(
        self, conversation_id: UUID, user_id: UUID, *, now: datetime
    ) -> None: ...

    # inbox
    async def notify(self, notifications: list[Notification]) -> None:
        """Insert. A message notice replaces the same person's unread notice for that
        conversation instead of stacking up."""
        ...

    async def notifications(
        self, user_id: UUID, *, unread_only: bool, cursor: str | None, limit: int
    ) -> Page[Notification]: ...

    async def unread_notifications(self, user_id: UUID) -> int: ...

    async def notifications_by_id(self, ids: list[UUID]) -> list[Notification]: ...

    async def unread_counts(self, user_ids: list[UUID]) -> dict[UUID, int]:
        """Unread inbox notices per person (absent means none), for the app icon's badge."""
        ...

    def take_notified(self) -> list[tuple[UUID, UUID]]:
        """``(tenant_id, id)`` of the notices ``notify`` stored in this transaction, once; the
        unit of work publishes them so the worker can push them."""
        ...

    async def mark_notifications_read(
        self, user_id: UUID, *, ids: list[UUID] | None, now: datetime
    ) -> int:
        """Mark these (or, with None, all) of the user's notices read; returns how many."""
        ...

    async def clear_message_notice(
        self, conversation_id: UUID, user_id: UUID, *, now: datetime
    ) -> None:
        """Reading a conversation marks its notice read too."""
        ...


@dataclass(frozen=True, slots=True)
class PushTarget:
    device_id: UUID
    user_id: UUID
    token: str


@dataclass(frozen=True, slots=True)
class PushTicket:
    """Expo's receipt id for one accepted message, checked later for delivery errors."""

    id: str
    tenant_id: UUID
    device_id: UUID


class PushRepository(Protocol):
    """Phones registered for push. Device rows are school data; the sweeps run platform-wide."""

    async def save_device(self, device: PushDevice) -> UUID:
        """Insert, or update the row that already has this token (a phone has one token, and the
        last person to sign in on it owns it). Returns the stored row's id."""
        ...

    async def remove_device(self, device_id: UUID, *, user_id: UUID) -> bool: ...

    async def targets(self, user_ids: list[UUID], *, now: datetime) -> list[PushTarget]:
        """Devices of these people whose sign-in is still live and whose account is active."""
        ...

    async def forget_tokens(self, tokens: list[str]) -> int:
        """Drop devices Expo says no longer exist (app removed, token rotated)."""
        ...

    async def add_tickets(self, tickets: list[PushTicket], *, now: datetime) -> None: ...

    async def tickets_to_check(self, *, sent_before: datetime, limit: int) -> list[PushTicket]:
        """Platform-wide: tickets old enough for Expo to have a receipt."""
        ...

    async def remove_tickets(self, ids: list[str]) -> None: ...

    async def remove_devices(self, device_ids: list[UUID]) -> int:
        """Platform-wide."""
        ...

    async def purge(self, *, tickets_before: datetime, devices_unseen_since: datetime) -> int:
        """Platform-wide: drop unchecked tickets past Expo's receipt window and phones not seen
        for months. Returns rows removed."""
        ...

    async def claim_due_announcements(
        self, *, now: datetime, oldest: datetime, limit: int
    ) -> list[tuple[UUID, UUID]]:
        """Platform-wide: mark live announcements not yet pushed as pushed and return their
        ``(tenant_id, id)``, skipping rows another worker holds. Announcements published before
        ``oldest`` (the worker was down) are marked without being returned."""
        ...
