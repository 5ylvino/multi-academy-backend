"""Persistence ports for consent and retention."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.privacy.consent import ConsentPurpose, DataConsent
from app.domain.privacy.retention import RetentionSettings


class PrivacyRepository(Protocol):
    async def active_consent(
        self, student_id: UUID, purpose: ConsentPurpose, *, for_update: bool = False
    ) -> DataConsent | None: ...

    async def consents(self, student_id: UUID) -> list[DataConsent]:
        """Every consent for a student, newest first, withdrawn ones included."""
        ...

    async def add_consent(self, consent: DataConsent) -> None:
        """Raises ``Conflict`` (``consent_exists``) if an active one exists for the purpose."""
        ...

    async def save_consent(self, consent: DataConsent) -> None: ...

    async def retention(self) -> RetentionSettings: ...

    async def save_retention(self, settings: RetentionSettings) -> None: ...

    async def delete_tutor_sessions(self, learner_id: UUID) -> int:
        """Erase a learner's AI tutor conversations (sessions, messages, questions)."""
        ...

    async def purge_expired(self, now: datetime, *, limit: int) -> tuple[int, int]:
        """Across every school (platform scope): delete ended tutor sessions and read
        notifications older than each school's retention. Returns (sessions, notifications)."""
        ...


__all__ = ["PrivacyRepository"]
