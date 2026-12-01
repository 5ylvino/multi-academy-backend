"""A school's late-fee rules, and charging them.

The worker charges every school with late fees turned on once an hour; a bursar can also run it
for their own school at once. Either way an invoice gets at most one late fee, the student's
unused credit is applied to it straight away, and the student and their parents are told.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.domain.communication.inbox import Notification, NotificationKind
from app.domain.finance.billing import Invoice
from app.domain.finance.late_fees import LateFeeKind, LateFeeRules, charge
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict
from app.use_cases.finance.billing import INVOICE_SERIES, invoice_number
from app.use_cases.finance.common import (
    MoneyView,
    load_settings,
    post_invoice_issued,
    settle,
)
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, SchoolTime, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

READ = "fees:view"
MANAGE = "fees:manage"
PAGE = 200


@dataclass(frozen=True, slots=True)
class LateFeeRulesView:
    enabled: bool
    kind: str
    flat_minor: int
    percent_bp: int
    grace_days: int
    cap_minor: int | None
    currency: str
    summary: str

    @classmethod
    def of(cls, r: LateFeeRules, currency: str) -> LateFeeRulesView:
        return cls(
            enabled=r.enabled,
            kind=r.kind.value,
            flat_minor=r.flat_minor,
            percent_bp=r.percent_bp,
            grace_days=r.grace_days,
            cap_minor=r.cap_minor,
            currency=currency,
            summary=(
                f"{r.describe(currency)}, charged once on an invoice still unpaid "
                f"{r.grace_days} day{'s' if r.grace_days != 1 else ''} after it was due"
                if r.enabled
                else "Late fees are off"
            ),
        )


@dataclass(frozen=True, slots=True)
class LateFeeRunView:
    charged: int
    total: MoneyView


def _fields(r: LateFeeRules) -> dict[str, Any]:
    return {
        "enabled": r.enabled,
        "kind": r.kind.value,
        "flat_minor": r.flat_minor,
        "percent_bp": r.percent_bp,
        "grace_days": r.grace_days,
        "cap_minor": r.cap_minor,
    }


class LateFees:
    def __init__(
        self, *, uow_factory: UnitOfWorkFactory, clock: Clock, school_time: SchoolTime
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._school_time = school_time

    async def rules(self, actor: Principal) -> LateFeeRulesView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            settings = await load_settings(uow, tenant_id)
            return LateFeeRulesView.of(await uow.finance.late_fee_rules(), settings.currency)

    async def set_rules(
        self,
        actor: Principal,
        *,
        enabled: bool | None,
        kind: LateFeeKind | None,
        flat_minor: int | None,
        percent_bp: int | None,
        grace_days: int | None,
        cap_minor: int | None,
        clear_cap: bool,
    ) -> LateFeeRulesView:
        """Takes effect from the next run. Fees already charged don't change."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            settings = await load_settings(uow, tenant_id)
            before = await uow.finance.late_fee_rules()
            after = before.changed(
                by=actor.user_id,
                enabled=enabled,
                kind=kind,
                flat_minor=flat_minor,
                percent_bp=percent_bp,
                grace_days=grace_days,
                cap_minor=cap_minor,
                clear_cap=clear_cap,
            )
            await uow.finance.save_late_fee_rules(after, self._clock.now())
            uow.audit(
                audit.by(
                    actor,
                    "finance.late_fee_rules_changed",
                    target_type="school",
                    target_id=tenant_id,
                    changes=audit.changes(_fields(before), _fields(after)),
                    currency=settings.currency,
                )
            )
            await uow.commit()
        return LateFeeRulesView.of(after, settings.currency)

    async def run_now(self, actor: Principal) -> LateFeeRunView:
        """Charge late fees in the actor's school now instead of waiting for the hourly run."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            rules = await uow.finance.late_fee_rules()
            currency = (await load_settings(uow, tenant_id)).currency
        if not rules.enabled:
            raise Conflict("Turn late fees on first.", code="late_fees_off")
        charged, total_minor = await self._charge_school(tenant_id, actor=actor)
        return LateFeeRunView(charged, MoneyView(total_minor, currency))

    async def run(self) -> int:
        """The worker step: charge every school with late fees on. Safe on several workers at
        once (each invoice is locked, and the database allows one late fee per invoice).
        Returns how many fees were charged."""
        async with self._uow_factory(Scope.platform_wide(), read_only=True) as uow:
            schools = await uow.finance.schools_with_late_fees()
        charged = 0
        for tenant_id in schools:
            count, _ = await self._charge_school(tenant_id, actor=None)
            charged += count
        return charged

    # ---- helpers -------------------------------------------------------------------------

    async def _charge_school(self, tenant_id: UUID, *, actor: Principal | None) -> tuple[int, int]:
        today = (await self._school_time.now_local(tenant_id)).date()
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            rules = await uow.finance.late_fee_rules()
        if not rules.enabled:
            return 0, 0
        overdue_since = rules.cutoff(today)
        charged = total_minor = 0
        after: UUID | None = None
        while True:
            async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
                ids = await uow.finance.late_fee_candidates(overdue_since, after=after, limit=PAGE)
            for invoice_id in ids:
                try:
                    fee = await self._charge_one(tenant_id, invoice_id, today, actor=actor)
                except Conflict as exc:
                    if exc.code != "late_fee_already_charged":
                        raise
                    continue  # another worker got there first
                if fee is not None:
                    charged += 1
                    total_minor += fee.total.amount_minor
            if len(ids) < PAGE:
                return charged, total_minor
            after = ids[-1]

    async def _charge_one(
        self, tenant_id: UUID, invoice_id: UUID, today: date, *, actor: Principal | None
    ) -> Invoice | None:
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            rules = await uow.finance.late_fee_rules()  # re-read: may have changed meanwhile
            peek = await uow.finance.get_invoice(invoice_id)
            if peek is None or not rules.enabled:
                return None
            await uow.finance.lock_student(peek.student_id)
            source = await uow.finance.get_invoice(invoice_id, for_update=True)
            by = actor.user_id if actor is not None else rules.set_by
            if source is None or by is None:
                return None
            now = self._clock.now()
            if rules.fee_for(source, today).is_zero:
                return None
            fee = charge(
                source,
                rules,
                number=invoice_number(await uow.finance.next_number(INVOICE_SERIES), today.year),
                today=today,
                by=by,
                now=now,
            )
            if fee is None:
                return None
            await uow.finance.add_invoices([fee])
            uow.track(fee)
            await post_invoice_issued(uow, fee, by=by, now=now)
            await settle(uow, tenant_id=tenant_id, student_id=source.student_id, by=by, now=now)
            await self._tell_family(uow, source, fee, now=now)
            details: dict[str, Any] = {
                "number": fee.number,
                "late_fee_for": str(source.id),
                "source_number": source.number,
                "student_id": str(source.student_id),
                "amount_minor": fee.total.amount_minor,
                "currency": fee.currency,
                "rule": rules.describe(fee.currency),
            }
            uow.audit(
                audit.by(
                    actor,
                    "finance.late_fee_charged",
                    target_type="invoice",
                    target_id=fee.id,
                    **details,
                )
                if actor is not None
                else audit.system(
                    "finance.late_fee_charged",
                    target_type="invoice",
                    target_id=fee.id,
                    tenant_id=tenant_id,
                    automatic=True,
                    **details,
                )
            )
            await uow.commit()
        return fee

    async def _tell_family(
        self, uow: UnitOfWork, source: Invoice, fee: Invoice, *, now: datetime
    ) -> None:
        people = {source.student_id} | {
            g.parent_id for g in await uow.guardians.guardians_of(source.student_id)
        }
        await uow.communication.notify(
            [
                Notification.new(
                    tenant_id=fee.tenant_id,
                    user_id=person,
                    kind=NotificationKind.GENERAL,
                    title=f"Late fee added to invoice {source.number}",
                    body=(
                        f"Invoice {source.number} is overdue, so the school's late fee of "
                        f"{fee.total} was added as invoice {fee.number}. Please contact the "
                        "school's bursary if you think this is a mistake."
                    ),
                    link_type="invoice",
                    link_id=fee.id,
                    now=now,
                )
                for person in sorted(people)
            ]
        )


__all__ = ["LateFeeRulesView", "LateFeeRunView", "LateFees"]
