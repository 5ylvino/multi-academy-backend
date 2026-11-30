from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnClause, delete, func, literal_column, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.privacy.consent import ConsentMethod, ConsentPurpose, DataConsent
from app.domain.privacy.retention import BOUNDS, RecordType, RetentionSettings
from app.domain.shared.errors import Conflict
from app.infrastructure.persistence.models.communication import NotificationRow
from app.infrastructure.persistence.models.privacy import DataConsentRow, RetentionSettingsRow
from app.infrastructure.persistence.models.tutoring import TutorSessionRow
from app.infrastructure.persistence.repositories.scope_state import ScopeState

_DAY: ColumnClause[Any] = literal_column("interval '1 day'")


def _consent(r: DataConsentRow) -> DataConsent:
    return DataConsent(
        id=r.id,
        tenant_id=r.tenant_id,
        student_id=r.student_id,
        purpose=ConsentPurpose(r.purpose),
        method=ConsentMethod(r.method),
        given_by=r.given_by,
        note=r.note,
        given_at=r.given_at,
        withdrawn_at=r.withdrawn_at,
        withdrawn_by=r.withdrawn_by,
    )


class SqlPrivacyRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Privacy records need a tenant scope.")
        return self._scope.tenant_id

    async def active_consent(
        self, student_id: UUID, purpose: ConsentPurpose, *, for_update: bool = False
    ) -> DataConsent | None:
        stmt = select(DataConsentRow).where(
            DataConsentRow.tenant_id == self._tid,
            DataConsentRow.student_id == student_id,
            DataConsentRow.purpose == purpose.value,
            DataConsentRow.withdrawn_at.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update()
        row = await self._s.scalar(stmt)
        return _consent(row) if row is not None else None

    async def consents(self, student_id: UUID) -> list[DataConsent]:
        rows = await self._s.scalars(
            select(DataConsentRow)
            .where(DataConsentRow.tenant_id == self._tid, DataConsentRow.student_id == student_id)
            .order_by(DataConsentRow.given_at.desc(), DataConsentRow.id)
        )
        return [_consent(r) for r in rows]

    async def add_consent(self, consent: DataConsent) -> None:
        row = DataConsentRow(
            tenant_id=consent.tenant_id,
            id=consent.id,
            student_id=consent.student_id,
            purpose=consent.purpose.value,
            method=consent.method.value,
            given_by=consent.given_by,
            note=consent.note,
            given_at=consent.given_at,
        )
        try:
            async with self._s.begin_nested():
                self._s.add(row)
                await self._s.flush()
        except IntegrityError as exc:
            if "uq_privacy_consents_active" in str(exc.orig):
                raise Conflict("Consent is already given for this.", code="consent_exists") from exc
            raise

    async def save_consent(self, consent: DataConsent) -> None:
        row = await self._s.get(DataConsentRow, (self._tid, consent.id))
        if row is None:
            raise RuntimeError("Consent row missing.")
        row.withdrawn_at = consent.withdrawn_at
        row.withdrawn_by = consent.withdrawn_by
        await self._s.flush()

    async def retention(self) -> RetentionSettings:
        row = await self._s.get(RetentionSettingsRow, self._tid)
        if row is None:
            return RetentionSettings()
        return RetentionSettings(
            tutor_conversation_days=row.tutor_conversation_days,
            read_notification_days=row.read_notification_days,
        )

    async def save_retention(self, settings: RetentionSettings) -> None:
        values = {
            "tutor_conversation_days": settings.tutor_conversation_days,
            "read_notification_days": settings.read_notification_days,
        }
        stmt = pg_insert(RetentionSettingsRow).values(tenant_id=self._tid, **values)
        await self._s.execute(stmt.on_conflict_do_update(index_elements=["tenant_id"], set_=values))

    async def delete_tutor_sessions(self, learner_id: UUID) -> int:
        result = await self._s.execute(
            delete(TutorSessionRow)
            .where(
                TutorSessionRow.tenant_id == self._tid,
                TutorSessionRow.learner_id == learner_id,
            )
            .returning(TutorSessionRow.id)
        )
        return len(result.all())

    async def purge_expired(self, now: datetime, *, limit: int) -> tuple[int, int]:
        if not self._scope.platform:
            raise RuntimeError("Retention runs across schools and needs the platform scope.")
        r = RetentionSettingsRow
        tutor_default = BOUNDS[RecordType.TUTOR_CONVERSATIONS][0]
        notice_default = BOUNDS[RecordType.READ_NOTIFICATIONS][0]

        s = TutorSessionRow
        old_sessions = (
            select(s.tenant_id, s.id)
            .outerjoin(r, r.tenant_id == s.tenant_id)
            .where(
                s.claimed_at.is_(None),
                s.last_turn_at
                < now - func.coalesce(r.tutor_conversation_days, tutor_default) * _DAY,
            )
            .limit(limit)
            .with_for_update(of=s, skip_locked=True)
        )
        sessions = await self._s.execute(
            delete(s)
            .where(tuple_(s.tenant_id, s.id).in_(old_sessions))
            .returning(s.id)
            .execution_options(synchronize_session=False)
        )

        n = NotificationRow
        old_notices = (
            select(n.tenant_id, n.id)
            .outerjoin(r, r.tenant_id == n.tenant_id)
            .where(
                n.read_at.is_not(None),
                n.read_at < now - func.coalesce(r.read_notification_days, notice_default) * _DAY,
            )
            .limit(limit)
            .with_for_update(of=n, skip_locked=True)
        )
        notices = await self._s.execute(
            delete(n)
            .where(tuple_(n.tenant_id, n.id).in_(old_notices))
            .returning(n.id)
            .execution_options(synchronize_session=False)
        )
        return len(sessions.all()), len(notices.all())
