"""Repository ports for identity. Implemented in infrastructure."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.identity.admission import AdmissionPattern
from app.domain.identity.guardians import GuardianLink
from app.domain.identity.invite import UserInvite
from app.domain.identity.mfa import TotpFactor
from app.domain.identity.people_import import PeopleImportRecord
from app.domain.identity.profile import PersonProfile
from app.domain.identity.session import RefreshSession
from app.domain.identity.user import UserAccount
from app.domain.shared.value_objects import EmailAddress, Page


@dataclass(frozen=True, slots=True)
class SectionFilter:
    """People a section's staff may see: staff of those sections, staff who serve the whole
    school (no section roles, not in any section), students in classes of those levels this
    session, and those students' guardians."""

    section_ids: frozenset[UUID]
    levels: frozenset[str]
    section_roles: frozenset[str]
    session_id: UUID | None


class UserRepository(Protocol):
    """School users are read inside the current tenant scope; platform users have none."""

    async def get(self, user_id: UUID) -> UserAccount | None: ...

    async def get_school_user_by_email(
        self, tenant_id: UUID, email: EmailAddress
    ) -> UserAccount | None: ...

    async def get_platform_user_by_email(self, email: EmailAddress) -> UserAccount | None: ...

    async def add(self, user: UserAccount) -> None: ...

    async def save(self, user: UserAccount) -> None: ...

    async def school_users_with_access(
        self, tenant_id: UUID, *, roles: frozenset[str], capability: str
    ) -> list[UserAccount]:
        """Active users holding any of ``roles``, the ``capability``, or primary ownership."""
        ...

    async def school_names(self, user_ids: set[UUID]) -> dict[UUID, str]:
        """Full names of school users in the current scope, for lists and exports."""
        ...

    async def school_users_by_emails(self, emails: set[str]) -> dict[str, UserAccount]:
        """School users in the current scope with any of these (normalised) emails."""
        ...

    async def student_names(self) -> list[tuple[UUID, str]]:
        """Every student account in the current scope (any status), for spotting duplicates."""
        ...

    async def school_users_with_roles(
        self, tenant_id: UUID, roles: frozenset[str]
    ) -> list[UserAccount]:
        """Active users holding any of ``roles``, by name. For registers, not for listing."""
        ...

    async def list_school_users(
        self,
        tenant_id: UUID,
        *,
        role: str | None,
        search: str | None,
        cursor: str | None,
        limit: int,
        within: SectionFilter | None = None,
        any_roles: frozenset[str] | None = None,
        active_only: bool = False,
    ) -> Page[UserAccount]:
        """``within`` limits the list to one part of the school (see ``SectionFilter``).
        ``any_roles`` keeps people holding at least one of those roles; ``active_only`` leaves out
        invited and deactivated accounts."""
        ...


class ProfileRepository(Protocol):
    """People's school records (tenant-scoped)."""

    async def get(self, user_id: UUID) -> PersonProfile | None: ...

    async def many(self, user_ids: set[UUID]) -> dict[UUID, PersonProfile]: ...

    async def save(self, profile: PersonProfile) -> None:
        """Insert or update. Raises ``Conflict`` (``admission_no_taken``) for a number in use."""
        ...

    async def user_by_admission_no(self, admission_no: str) -> UUID | None: ...

    async def users_by_admission_nos(self, admission_nos: set[str]) -> dict[str, UUID]:
        """Who holds each of these (upper-cased) admission numbers; numbers nobody holds are
        absent."""
        ...

    async def next_admission_number(self, year: int) -> int:
        """Reserve the next number of a sequence (safe under concurrency). ``year`` is the
        pattern's counter key: the year, or 0 for a sequence that never restarts."""
        ...

    async def last_admission_number(self, key: int) -> int:
        """The last number issued from a sequence; 0 if none yet."""
        ...

    async def set_admission_counter(self, key: int, last_number: int) -> None:
        """Make the next number issued ``last_number + 1``."""
        ...

    async def admission_pattern(self) -> AdmissionPattern: ...

    async def save_admission_pattern(self, pattern: AdmissionPattern) -> None: ...


class PeopleImportRepository(Protocol):
    """Saved spreadsheet imports (tenant-scoped)."""

    async def add(self, record: PeopleImportRecord) -> bool:
        """False when an import with this id was already saved."""
        ...

    async def recent(self, limit: int) -> list[PeopleImportRecord]:
        """Newest first."""
        ...


class InviteRepository(Protocol):
    async def add(self, invite: UserInvite) -> None: ...

    async def get_by_token_hash(self, tenant_id: UUID, token_hash: str) -> UserInvite | None: ...

    async def save(self, invite: UserInvite) -> None: ...

    async def expire_open(self, user_id: UUID, now: datetime) -> None:
        """Retire every unused invitation of the person."""
        ...


@dataclass(frozen=True, slots=True)
class SessionSummary:
    """One signed-in device: the newest token of a session family."""

    family_id: UUID
    started_at: datetime
    last_active_at: datetime
    expires_at: datetime
    user_agent: str | None
    ip_address: str | None


class RefreshSessionRepository(Protocol):
    async def get_by_token_hash(self, token_hash: str) -> RefreshSession | None: ...

    async def add(self, session: RefreshSession) -> None: ...

    async def save(self, session: RefreshSession) -> None: ...

    async def revoke_family(self, family_id: UUID, now: datetime) -> int: ...

    async def active_for_user(self, user_id: UUID, now: datetime) -> list[SessionSummary]: ...

    async def revoke_all_for_user(
        self, user_id: UUID, now: datetime, *, keep_family: UUID | None = None
    ) -> set[UUID]:
        """Revoke the person's sessions (all but ``keep_family``); returns the open families."""
        ...


class MfaRepository(Protocol):
    async def get(self, user_id: UUID) -> TotpFactor | None: ...

    async def upsert(self, factor: TotpFactor) -> None: ...

    async def delete(self, user_id: UUID) -> None: ...


class GuardianRepository(Protocol):
    """Scoped to the current school."""

    async def add(self, link: GuardianLink) -> bool:
        """False if the link already exists."""
        ...

    async def remove(self, parent_id: UUID, student_id: UUID) -> bool: ...

    async def guardians_of(self, student_id: UUID) -> list[GuardianLink]: ...

    async def guardians_of_many(self, student_ids: set[UUID]) -> dict[UUID, set[UUID]]:
        """Each student's guardian ids; students with none are left out."""
        ...

    async def children_of(self, parent_id: UUID) -> list[GuardianLink]: ...

    async def is_guardian(self, parent_id: UUID, student_id: UUID) -> bool: ...
