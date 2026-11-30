"""Sections of a school and the staff assigned to them."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import String, cast, delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.academics.grade_levels import GradeLevel, Stage
from app.domain.academics.sections import Section, SectionFeature
from app.infrastructure.persistence.models.academics import (
    GradeLevelRow,
    SectionFeatureRow,
    SectionRoleRow,
    SectionRow,
    SectionStaffRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState


class SqlSectionRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Sections need a tenant scope.")
        return self._scope.tenant_id

    async def list_sections(self) -> list[Section]:
        """Sections in the order of their youngest level."""
        rows = (
            await self._s.scalars(select(SectionRow).where(SectionRow.tenant_id == self._tid))
        ).all()
        levels: dict[UUID, list[GradeLevelRow]] = {}
        for lv in (
            await self._s.scalars(
                select(GradeLevelRow).where(
                    GradeLevelRow.tenant_id == self._tid, GradeLevelRow.active
                )
            )
        ).all():
            levels.setdefault(lv.section_id, []).append(lv)
        features: dict[UUID, set[SectionFeature]] = {}
        for ft in (
            await self._s.scalars(
                select(SectionFeatureRow).where(SectionFeatureRow.tenant_id == self._tid)
            )
        ).all():
            features.setdefault(ft.section_id, set()).add(SectionFeature(ft.feature))
        sections = [
            Section(
                id=r.id,
                tenant_id=r.tenant_id,
                name=r.name,
                code=r.code,
                levels=frozenset(lv.code for lv in levels.get(r.id, [])),
                stages=frozenset(Stage(lv.stage) for lv in levels.get(r.id, [])),
                created_at=r.created_at,
                features=frozenset(features.get(r.id, set())),
            )
            for r in rows
        ]
        first = {sid: min(lv.ordinal for lv in lvs) for sid, lvs in levels.items()}
        return sorted(sections, key=lambda s: (first.get(s.id, 999), s.name))

    async def get_section(self, section_id: UUID) -> Section | None:
        return next((s for s in await self.list_sections() if s.id == section_id), None)

    async def lock(self) -> None:
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"sections:{self._tid}"},
        )

    async def save_arrangement(
        self,
        sections: list[Section],
        removed: list[UUID],
        placement: dict[str, UUID] | None = None,
    ) -> None:
        tid = self._tid
        # Codes follow the names, so a rename can swap codes between sections: clear them first
        # to keep the unique index happy.
        kept = [s.id for s in sections]
        if kept:
            await self._s.execute(
                update(SectionRow)
                .where(SectionRow.tenant_id == tid, SectionRow.id.in_(kept))
                .values(code=cast(SectionRow.id, String(40)))
            )
        for section in sections:
            stmt = insert(SectionRow).values(
                tenant_id=tid,
                id=section.id,
                name=section.name,
                code=section.code,
                created_at=section.created_at,
            )
            await self._s.execute(
                stmt.on_conflict_do_update(
                    index_elements=[SectionRow.tenant_id, SectionRow.id],
                    set_={"name": stmt.excluded.name, "code": stmt.excluded.code},
                )
            )
        for code, section_id in (placement or {}).items():
            await self._s.execute(
                update(GradeLevelRow)
                .where(GradeLevelRow.tenant_id == tid, GradeLevelRow.code == code)
                .values(section_id=section_id)
            )
        if removed:
            await self._s.execute(
                delete(SectionFeatureRow).where(
                    SectionFeatureRow.tenant_id == tid, SectionFeatureRow.section_id.in_(removed)
                )
            )
            await self._s.execute(
                delete(SectionRow).where(SectionRow.tenant_id == tid, SectionRow.id.in_(removed))
            )
        if kept:
            await self._s.execute(
                delete(SectionFeatureRow).where(
                    SectionFeatureRow.tenant_id == tid, SectionFeatureRow.section_id.in_(kept)
                )
            )
        feature_rows = [
            {"tenant_id": tid, "section_id": section.id, "feature": f.value}
            for section in sections
            for f in section.features
        ]
        if feature_rows:
            await self._s.execute(insert(SectionFeatureRow).values(feature_rows))

    # ---- grade levels -------------------------------------------------------------------

    async def grade_levels(self, *, include_inactive: bool = False) -> list[GradeLevel]:
        stmt = select(GradeLevelRow).where(GradeLevelRow.tenant_id == self._tid)
        if not include_inactive:
            stmt = stmt.where(GradeLevelRow.active)
        rows = (await self._s.scalars(stmt.order_by(GradeLevelRow.ordinal))).all()
        return [
            GradeLevel(
                tenant_id=r.tenant_id,
                code=r.code,
                name=r.name,
                ordinal=r.ordinal,
                stage=Stage(r.stage),
                section_id=r.section_id,
                active=r.active,
                created_at=r.created_at,
            )
            for r in rows
        ]

    async def save_grade_levels(self, levels: list[GradeLevel]) -> None:
        """Insert or update each level (code is the key; codes never change)."""
        for g in levels:
            stmt = insert(GradeLevelRow).values(
                tenant_id=self._tid,
                code=g.code,
                name=g.name,
                ordinal=g.ordinal,
                stage=g.stage.value,
                section_id=g.section_id,
                active=g.active,
                created_at=g.created_at,
            )
            await self._s.execute(
                stmt.on_conflict_do_update(
                    index_elements=[GradeLevelRow.tenant_id, GradeLevelRow.code],
                    set_={
                        "name": stmt.excluded.name,
                        "ordinal": stmt.excluded.ordinal,
                        "stage": stmt.excluded.stage,
                        "section_id": stmt.excluded.section_id,
                        "active": stmt.excluded.active,
                    },
                )
            )
        await self._s.flush()

    async def per_section_roles(self) -> set[str]:
        rows = await self._s.scalars(
            select(SectionRoleRow.role).where(SectionRoleRow.tenant_id == self._tid)
        )
        return set(rows.all())

    async def set_per_section_roles(self, roles: set[str]) -> None:
        await self._s.execute(delete(SectionRoleRow).where(SectionRoleRow.tenant_id == self._tid))
        if roles:
            await self._s.execute(
                insert(SectionRoleRow).values([{"tenant_id": self._tid, "role": r} for r in roles])
            )

    async def sections_of(self, user_id: UUID) -> set[UUID]:
        return (await self.staff_sections({user_id})).get(user_id, set())

    async def staff_of(self, section_id: UUID) -> set[UUID]:
        rows = await self._s.scalars(
            select(SectionStaffRow.user_id).where(
                SectionStaffRow.tenant_id == self._tid, SectionStaffRow.section_id == section_id
            )
        )
        return set(rows.all())

    async def staff_sections(self, user_ids: set[UUID]) -> dict[UUID, set[UUID]]:
        if not user_ids:
            return {}
        rows = await self._s.execute(
            select(SectionStaffRow.user_id, SectionStaffRow.section_id).where(
                SectionStaffRow.tenant_id == self._tid, SectionStaffRow.user_id.in_(user_ids)
            )
        )
        found: dict[UUID, set[UUID]] = {}
        for user_id, section_id in rows.all():
            found.setdefault(user_id, set()).add(section_id)
        return found

    async def assign(
        self, user_id: UUID, section_ids: set[UUID], *, by: UUID, now: datetime
    ) -> None:
        tid = self._tid
        await self._s.execute(
            delete(SectionStaffRow).where(
                SectionStaffRow.tenant_id == tid,
                SectionStaffRow.user_id == user_id,
                SectionStaffRow.section_id.not_in(section_ids) if section_ids else text("true"),
            )
        )
        if section_ids:
            await self._s.execute(
                insert(SectionStaffRow)
                .values(
                    [
                        {
                            "tenant_id": tid,
                            "section_id": s,
                            "user_id": user_id,
                            "assigned_by": by,
                            "assigned_at": now,
                        }
                        for s in section_ids
                    ]
                )
                .on_conflict_do_nothing()
            )

    async def release_staff(self, section_id: UUID) -> set[UUID]:
        people = await self.staff_of(section_id)
        await self._s.execute(
            delete(SectionStaffRow).where(
                SectionStaffRow.tenant_id == self._tid, SectionStaffRow.section_id == section_id
            )
        )
        return people

    async def add_staff(
        self, section_ids: set[UUID], user_ids: set[UUID], *, by: UUID, now: datetime
    ) -> None:
        rows = [
            {
                "tenant_id": self._tid,
                "section_id": s,
                "user_id": u,
                "assigned_by": by,
                "assigned_at": now,
            }
            for s in section_ids
            for u in user_ids
        ]
        if rows:
            await self._s.execute(insert(SectionStaffRow).values(rows).on_conflict_do_nothing())
