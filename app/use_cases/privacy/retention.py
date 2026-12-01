"""Retention settings, and the worker step that removes records past them."""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.identity.roles import Realm
from app.domain.privacy.retention import RetentionSettings
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

CONFIGURE = "organization_settings:configure"
BATCH = 500


@dataclass(frozen=True, slots=True)
class RetentionView:
    tutor_conversation_days: int
    read_notification_days: int

    @classmethod
    def of(cls, s: RetentionSettings) -> RetentionView:
        return cls(s.tutor_conversation_days, s.read_notification_days)


def _fields(s: RetentionSettings) -> dict[str, int]:
    return {
        "tutor_conversation_days": s.tutor_conversation_days,
        "read_notification_days": s.read_notification_days,
    }


class Retention:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def settings(self, actor: Principal) -> RetentionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(CONFIGURE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            return RetentionView.of(await uow.privacy.retention())

    async def update(
        self,
        actor: Principal,
        *,
        tutor_conversation_days: int | None,
        read_notification_days: int | None,
    ) -> RetentionView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(CONFIGURE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await uow.privacy.retention()
            after = before.changed(
                tutor_conversation_days=tutor_conversation_days,
                read_notification_days=read_notification_days,
            )
            await uow.privacy.save_retention(after)
            uow.audit(
                audit.by(
                    actor,
                    "privacy.retention_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    before=_fields(before),
                    after=_fields(after),
                )
            )
            await uow.commit()
        return RetentionView.of(after)

    async def purge(self, *, limit: int = BATCH) -> tuple[int, int]:
        """Deletes one batch of expired records across schools; safe on several workers.
        Returns (tutor sessions, notifications) removed."""
        async with self._uow_factory(Scope.platform_wide()) as uow:
            removed = await uow.privacy.purge_expired(self._clock.now(), limit=limit)
            await uow.commit()  # audit: not needed. Scheduled deletion under the school's policy.
        return removed


__all__ = ["Retention", "RetentionView"]
