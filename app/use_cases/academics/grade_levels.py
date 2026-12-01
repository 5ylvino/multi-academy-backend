"""The school's levels: set up from a preset at sign-up, then edited by the school.

Everyone at the school can read the list (screens group by it). Staff with
``grade_levels:manage`` add levels, rename them, change their stage or order, and retire levels
no class uses any more. Codes never change once created, because classes, subjects, fees,
schemes and history refer to them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.domain.academics.grade_levels import (
    MAX_GRADE_LEVELS,
    GradeLevel,
    Preset,
    Stage,
    check_code,
    check_name,
    plan_from_preset,
)
from app.domain.academics.sections import Section
from app.domain.identity.roles import Realm
from app.domain.shared.errors import Conflict, NotFound, ValidationFailed
from app.use_cases.shared import audit
from app.use_cases.shared.ports import Clock, Scope, UnitOfWork, UnitOfWorkFactory
from app.use_cases.shared.principal import Principal

MANAGE = "grade_levels:manage"


@dataclass(frozen=True, slots=True)
class GradeLevelView:
    code: str
    name: str
    ordinal: int
    stage: str
    section_id: UUID
    active: bool

    @classmethod
    def of(cls, g: GradeLevel) -> GradeLevelView:
        return cls(g.code, g.name, g.ordinal, g.stage.value, g.section_id, g.active)


async def create_structure(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    preset: Preset,
    offered: Sequence[str] | None,
    sections: Sequence[tuple[str, Sequence[str]]] | None,
    now: datetime,
) -> tuple[list[Section], list[GradeLevel]]:
    """A new school's sections and levels from a preset."""
    grades, groups = plan_from_preset(preset, offered=offered, sections=sections)
    stage_of = {g.code: g.stage for g in grades}
    made: list[Section] = []
    section_of: dict[str, UUID] = {}
    for name, members in groups:
        section = Section.create(
            tenant_id=tenant_id, name=name, stages={stage_of[c] for c in members}, now=now
        )
        section.levels = frozenset(members)
        made.append(section)
        section_of.update(dict.fromkeys(members, section.id))
    codes = [s.code for s in made]
    if len(set(codes)) != len(codes):
        raise ValidationFailed("Give each section a different name.", code="section_name_taken")
    levels = [
        GradeLevel.create(
            tenant_id=tenant_id,
            code=g.code,
            name=g.name,
            ordinal=i,
            stage=g.stage,
            section_id=section_of[g.code],
            now=now,
        )
        for i, g in enumerate(grades, start=1)
    ]
    await uow.sections.save_arrangement(made, removed=[])
    await uow.sections.save_grade_levels(levels)
    return made, levels


def _stage(value: str) -> Stage:
    try:
        return Stage(value)
    except ValueError as exc:
        raise ValidationFailed(
            "Pick a stage: early_childhood, primary, lower_secondary or upper_secondary.",
            details={"field": "stage"},
        ) from exc


async def require_level(uow: UnitOfWork, code: str, field: str = "grade_level") -> GradeLevel:
    """An active level of this school, or a clear error."""
    clean = check_code(code, field)
    for level in await uow.sections.grade_levels():
        if level.code == clean:
            return level
    raise ValidationFailed("Pick a level your school teaches.", details={"field": field})


class GradeLevels:
    def __init__(self, *, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def _now(self) -> datetime:
        return self._clock.now()

    async def list_all(
        self, actor: Principal, *, include_retired: bool = False
    ) -> list[GradeLevelView]:
        actor.require_realm(Realm.SCHOOL)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id), read_only=True) as uow:
            levels = await uow.sections.grade_levels(include_inactive=include_retired)
        return [GradeLevelView.of(g) for g in levels]

    async def add(
        self,
        actor: Principal,
        *,
        code: str,
        name: str,
        stage: str,
        section_id: UUID,
        after: str | None,
    ) -> list[GradeLevelView]:
        """Add a level after ``after`` (or first when None)."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            await uow.sections.lock()
            everything = await uow.sections.grade_levels(include_inactive=True)
            if len(everything) >= MAX_GRADE_LEVELS:
                raise Conflict(
                    f"A school can have at most {MAX_GRADE_LEVELS} levels.",
                    code="too_many_levels",
                )
            if await uow.sections.get_section(section_id) is None:
                raise ValidationFailed(
                    "Pick a section of your school.", details={"field": "section_id"}
                )
            level = GradeLevel.create(
                tenant_id=tenant_id,
                code=code,
                name=name,
                ordinal=1,
                stage=_stage(stage),
                section_id=section_id,
                now=self._now(),
            )
            if any(g.code == level.code for g in everything):
                raise Conflict("That code is already used.", details={"field": "code"})
            ordered = sorted(everything, key=lambda g: g.ordinal)
            position = 0
            if after is not None:
                codes = [g.code for g in ordered]
                if after not in codes:
                    raise ValidationFailed("Pick a level to follow.", details={"field": "after"})
                position = codes.index(after) + 1
            ordered.insert(position, level)
            for i, g in enumerate(ordered, start=1):
                g.ordinal = i
            await uow.sections.save_grade_levels(ordered)
            uow.audit(
                audit.by(
                    actor,
                    "academics.grade_level_added",
                    target_type="grade_level",
                    target_id=level.code,
                    name=level.name,
                    stage=level.stage.value,
                    section_id=str(section_id),
                )
            )
            await uow.commit()
        return await self.list_all(actor)

    async def update(
        self, actor: Principal, code: str, *, name: str | None, stage: str | None
    ) -> list[GradeLevelView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await uow.sections.lock()
            level = await self._get(uow, code)
            before = {"name": level.name, "stage": level.stage.value}
            if name is not None:
                level.name = check_name(name)
            if stage is not None:
                level.stage = _stage(stage)
            await uow.sections.save_grade_levels([level])
            after = {"name": level.name, "stage": level.stage.value}
            if before != after:
                uow.audit(
                    audit.by(
                        actor,
                        "academics.grade_level_changed",
                        target_type="grade_level",
                        target_id=level.code,
                        before=before,
                        after=after,
                    )
                )
            await uow.commit()  # audit: written above when something changed.
        return await self.list_all(actor)

    async def reorder(self, actor: Principal, codes: list[str]) -> list[GradeLevelView]:
        """Put the active levels in this order (youngest first). Promotion follows it."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await uow.sections.lock()
            everything = await uow.sections.grade_levels(include_inactive=True)
            active = {g.code: g for g in everything if g.active}
            wanted = [check_code(c, "codes") for c in codes]
            if sorted(wanted) != sorted(active):
                raise ValidationFailed(
                    "List every active level exactly once.", details={"field": "codes"}
                )
            before = [g.code for g in sorted(active.values(), key=lambda g: g.ordinal)]
            retired = sorted((g for g in everything if not g.active), key=lambda g: g.ordinal)
            for i, g in enumerate([active[c] for c in wanted] + retired, start=1):
                g.ordinal = i
            await uow.sections.save_grade_levels(everything)
            if before != wanted:
                uow.audit(
                    audit.by(
                        actor,
                        "academics.grade_levels_reordered",
                        target_type="school",
                        target_id=actor.school_tenant_id,
                        before=before,
                        after=wanted,
                    )
                )
            await uow.commit()  # audit: written above when the order changed.
        return await self.list_all(actor)

    async def set_active(self, actor: Principal, code: str, *, active: bool) -> GradeLevelView:
        """Retire a level no active class uses, or bring a retired one back."""
        actor.require_realm(Realm.SCHOOL)
        actor.require(MANAGE)
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            await uow.sections.lock()
            level = await self._get(uow, code, include_inactive=True)
            if level.active == active:
                return GradeLevelView.of(level)
            if not active:
                if await uow.academics.list_classes(level=level.code, include_inactive=False):
                    raise Conflict("Close this level's classes first.", code="level_has_classes")
                if len(await uow.sections.grade_levels()) == 1:
                    raise Conflict("Your school needs at least one level.", code="last_level")
            level.active = active
            await uow.sections.save_grade_levels([level])
            uow.audit(
                audit.by(
                    actor,
                    "academics.grade_level_restored" if active else "academics.grade_level_retired",
                    target_type="grade_level",
                    target_id=level.code,
                )
            )
            await uow.commit()
        return GradeLevelView.of(level)

    @staticmethod
    async def _get(uow: UnitOfWork, code: str, *, include_inactive: bool = False) -> GradeLevel:
        clean = check_code(code)
        for level in await uow.sections.grade_levels(include_inactive=include_inactive):
            if level.code == clean:
                return level
        raise NotFound("Level not found.")
