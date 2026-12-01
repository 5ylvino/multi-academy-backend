"""Instalment plans and the school's family and staff-child discounts."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.domain.finance.plans import DiscountRules, InstalmentPlan, PlanPart
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

READ = "fees:view"
MANAGE = "fees:manage"
MAX_PLANS = 20


@dataclass(frozen=True, slots=True)
class PartView:
    share_bp: int
    days_after_start: int


@dataclass(frozen=True, slots=True)
class PlanView:
    id: UUID
    name: str
    parts: list[PartView]
    active: bool

    @classmethod
    def of(cls, p: InstalmentPlan) -> PlanView:
        return cls(
            p.id, p.name, [PartView(x.share_bp, x.days_after_start) for x in p.parts], p.active
        )


@dataclass(frozen=True, slots=True)
class DiscountRulesView:
    second_child_bp: int
    third_child_bp: int
    staff_child_bp: int

    @classmethod
    def of(cls, r: DiscountRules) -> DiscountRulesView:
        return cls(r.second_child_bp, r.third_child_bp, r.staff_child_bp)


class FeePlans:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def plans(self, actor: Principal, *, include_retired: bool = False) -> list[PlanView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            found = await uow.finance.list_plans(include_inactive=include_retired)
        return [PlanView.of(p) for p in found]

    async def add_plan(
        self, actor: Principal, *, name: str, parts: list[tuple[int, int]]
    ) -> PlanView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        plan = InstalmentPlan.create(
            tenant_id=actor.school_tenant_id,
            name=name,
            parts=[PlanPart(share, days) for share, days in parts],
            now=self._clock.now(),
        )
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            if len(await uow.finance.list_plans(include_inactive=True)) >= MAX_PLANS:
                raise ValidationFailed(f"A school has at most {MAX_PLANS} instalment plans.")
            await self._unique(uow, plan, other_than=None)
            await uow.finance.save_plan(plan)
            uow.audit(
                audit.by(
                    actor,
                    "finance.instalment_plan_added",
                    target_type="instalment_plan",
                    target_id=plan.id,
                    name=plan.name,
                    parts=[[p.share_bp, p.days_after_start] for p in plan.parts],
                )
            )
            await uow.commit()
        return PlanView.of(plan)

    async def update_plan(
        self,
        actor: Principal,
        plan_id: UUID,
        *,
        name: str | None,
        parts: list[tuple[int, int]] | None,
        active: bool | None,
    ) -> PlanView:
        """Invoices already issued keep their schedule; changes apply to the next billing."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            plan = await uow.finance.get_plan(plan_id)
            if plan is None:
                raise NotFound("Instalment plan not found.")
            before = PlanView.of(plan)
            plan.update(
                name=name,
                parts=None if parts is None else [PlanPart(a, b) for a, b in parts],
            )
            if active is not None:
                plan.active = active
            await self._unique(uow, plan, other_than=plan.id)
            await uow.finance.save_plan(plan)
            after = PlanView.of(plan)
            uow.audit(
                audit.by(
                    actor,
                    "finance.instalment_plan_changed",
                    target_type="instalment_plan",
                    target_id=plan.id,
                    before={"name": before.name, "active": before.active},
                    after={
                        "name": after.name,
                        "active": after.active,
                        "parts": [[p.share_bp, p.days_after_start] for p in plan.parts],
                    },
                )
            )
            await uow.commit()
        return after

    @staticmethod
    async def _unique(uow: UnitOfWork, plan: InstalmentPlan, *, other_than: UUID | None) -> None:
        if await uow.finance.plan_name_taken(plan.name, other_than=other_than):
            raise Conflict(
                "A plan with this name already exists.",
                details={"field": "name"},
                code="plan_name_taken",
            )

    async def discount_rules(self, actor: Principal) -> DiscountRulesView:
        actor.require_realm(Realm.SCHOOL)
        actor.require(READ)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            return DiscountRulesView.of(await uow.finance.discount_rules())

    async def set_discount_rules(
        self,
        actor: Principal,
        *,
        second_child_bp: int | None,
        third_child_bp: int | None,
        staff_child_bp: int | None,
    ) -> DiscountRulesView:
        """Applies to term invoices billed from now on; issued invoices don't change."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            before = await uow.finance.discount_rules()
            after = before.changed(
                second_child_bp=second_child_bp,
                third_child_bp=third_child_bp,
                staff_child_bp=staff_child_bp,
            )
            await uow.finance.save_discount_rules(after)
            uow.audit(
                audit.by(
                    actor,
                    "finance.discount_rules_changed",
                    target_type="school",
                    target_id=actor.school_tenant_id,
                    before=_fields(before),
                    after=_fields(after),
                )
            )
            await uow.commit()
        return DiscountRulesView.of(after)


def _fields(r: DiscountRules) -> dict[str, int]:
    return {
        "second_child_bp": r.second_child_bp,
        "third_child_bp": r.third_child_bp,
        "staff_child_bp": r.staff_child_bp,
    }


__all__ = ["DiscountRulesView", "FeePlans", "PlanView"]
