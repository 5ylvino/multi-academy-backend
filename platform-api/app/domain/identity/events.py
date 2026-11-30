"""Identity domain events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from app.domain.shared.events import DomainEvent


@dataclass(frozen=True, kw_only=True)
class UserCreated(DomainEvent):
    name: ClassVar[str] = "identity.user_created"
    user_id: UUID
    realm: str
    email: str | None


@dataclass(frozen=True, kw_only=True)
class UserLockedOut(DomainEvent):
    name: ClassVar[str] = "identity.user_locked_out"
    user_id: UUID


@dataclass(frozen=True, kw_only=True)
class RefreshTokenReuseDetected(DomainEvent):
    name: ClassVar[str] = "identity.refresh_token_reuse_detected"
    user_id: UUID
    family_id: UUID


@dataclass(frozen=True, kw_only=True)
class UserInvited(DomainEvent):
    name: ClassVar[str] = "identity.user_invited"
    sensitive_fields: ClassVar[frozenset[str]] = frozenset({"token"})
    user_id: UUID
    email: str
    full_name: str
    school_name: str
    school_slug: str
    token: str


@dataclass(frozen=True, kw_only=True)
class PasswordResetRequested(DomainEvent):
    """Someone asked for a reset link. The token only ever travels in the email."""

    name: ClassVar[str] = "identity.password_reset_requested"
    sensitive_fields: ClassVar[frozenset[str]] = frozenset({"token"})
    user_id: UUID
    realm: str
    email: str
    full_name: str
    school_slug: str | None
    school_name: str | None
    token: str
    expires_in_minutes: int


@dataclass(frozen=True, kw_only=True)
class PasswordChanged(DomainEvent):
    """The password was changed or reset. The person is told, in case it wasn't them."""

    name: ClassVar[str] = "identity.password_changed"
    user_id: UUID
    realm: str
    #: None for a student without an email address: nothing is sent.
    email: str | None
    full_name: str
    how: str  # "reset" or "changed"
