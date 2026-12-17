"""Identity repositories."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select, update
from sqlalchemy import delete as sa_delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.identity.admission import AdmissionPattern, YearStyle
from app.domain.identity.guardians import GuardianLink, Relationship
from app.domain.identity.invite import UserInvite
from app.domain.identity.mfa import TotpFactor
from app.domain.identity.people_import import ImportKind, PeopleImportRecord
from app.domain.identity.profile import Gender, PersonProfile
from app.domain.identity.repositories import SectionFilter, SessionSummary
from app.domain.identity.roles import Realm
from app.domain.identity.session import RefreshSession
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import Conflict, ValidationFailed
from app.domain.shared.value_objects import EmailAddress, Page
from app.infrastructure.persistence.models.academics import (
    EnrolmentRow,
    SchoolClassRow,
    SectionStaffRow,
)
from app.infrastructure.persistence.models.identity import (
    AdmissionCounterRow,
    AdmissionSettingsRow,
    AuthSessionRow,
    GuardianLinkRow,
    PeopleImportRow,
    PlatformMfaFactorRow,
    PlatformUserRow,
    SchoolMfaFactorRow,
    SchoolUserProfileRow,
    SchoolUserRow,
    UserInviteRow,
)
from app.infrastructure.persistence.repositories.scope_state import ScopeState

_STALE = "This record was changed by someone else. Reload and try again."


def _school_to_domain(row: SchoolUserRow) -> UserAccount:
    return UserAccount(
        id=row.id,
        realm=Realm.SCHOOL,
        tenant_id=row.tenant_id,
        email=EmailAddress(row.email) if row.email else None,
        full_name=row.full_name,
        password_hash=row.password_hash,
        roles=frozenset(row.roles),
        capabilities=frozenset(row.capabilities or ()),
        primary_owner=row.primary_owner,
        status=UserStatus(row.status),
        failed_login_count=row.failed_login_count,
        locked_until=row.locked_until,
        last_login_at=row.last_login_at,
        mfa_enabled=row.mfa_enabled,
        created_at=row.created_at,
        version=row.version,
    )


def _platform_to_domain(row: PlatformUserRow) -> UserAccount:
    return UserAccount(
        id=row.id,
        realm=Realm.PLATFORM,
        tenant_id=None,
        email=EmailAddress(row.email),
        full_name=row.full_name,
        password_hash=row.password_hash,
        roles=frozenset(row.roles),
        status=UserStatus(row.status),
        failed_login_count=row.failed_login_count,
        locked_until=row.locked_until,
        last_login_at=row.last_login_at,
        mfa_enabled=row.mfa_enabled,
        created_at=row.created_at,
        version=row.version,
    )


def _mutable_fields(user: UserAccount) -> dict[str, object]:
    return {
        "email": user.email.value if user.email else None,
        "full_name": user.full_name,
        "password_hash": user.password_hash,
        "roles": sorted(user.roles),
        "status": user.status.value,
        "failed_login_count": user.failed_login_count,
        "locked_until": user.locked_until,
        "last_login_at": user.last_login_at,
        "mfa_enabled": user.mfa_enabled,
    }


class SqlUserRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    async def get(self, user_id: UUID) -> UserAccount | None:
        if self._scope.tenant_id is not None:
            row = await self._s.scalar(
                select(SchoolUserRow).where(
                    SchoolUserRow.tenant_id == self._scope.tenant_id, SchoolUserRow.id == user_id
                )
            )
            return _school_to_domain(row) if row else None
        if self._scope.platform:
            prow = await self._s.get(PlatformUserRow, user_id)
            return _platform_to_domain(prow) if prow else None
        return None

    async def get_school_user_by_email(
        self, tenant_id: UUID, email: EmailAddress
    ) -> UserAccount | None:
        row = await self._s.scalar(
            select(SchoolUserRow).where(
                SchoolUserRow.tenant_id == tenant_id, SchoolUserRow.email == email.value
            )
        )
        return _school_to_domain(row) if row else None

    async def get_platform_user_by_email(self, email: EmailAddress) -> UserAccount | None:
        row = await self._s.scalar(
            select(PlatformUserRow).where(PlatformUserRow.email == email.value)
        )
        return _platform_to_domain(row) if row else None

    async def add(self, user: UserAccount) -> None:
        fields = _mutable_fields(user) | {
            "id": user.id,
            "created_at": user.created_at,
            "version": user.version,
        }
        if user.realm is Realm.SCHOOL:
            self._s.add(
                SchoolUserRow(
                    tenant_id=user.tenant_id,
                    capabilities=sorted(user.capabilities),
                    primary_owner=user.primary_owner,
                    **fields,
                )
            )
        else:
            self._s.add(PlatformUserRow(**fields))
        await self._s.flush()

    async def save(self, user: UserAccount) -> None:
        """Optimistic concurrency: the update only applies if nobody saved a newer version first."""
        values = _mutable_fields(user) | {
            "version": user.version + 1,
            "updated_at": datetime.now(UTC),
        }
        if user.realm is Realm.SCHOOL:
            stmt = (
                update(SchoolUserRow)
                .where(
                    SchoolUserRow.tenant_id == user.tenant_id,
                    SchoolUserRow.id == user.id,
                    SchoolUserRow.version == user.version,
                )
                .values(
                    **values,
                    capabilities=sorted(user.capabilities),
                    primary_owner=user.primary_owner,
                )
            )
        else:
            stmt = (
                update(PlatformUserRow)
                .where(PlatformUserRow.id == user.id, PlatformUserRow.version == user.version)
                .values(**values)
            )
        result = await self._s.execute(stmt.execution_options(synchronize_session=False))
        if result.rowcount != 1:  # type: ignore[attr-defined]
            raise Conflict(_STALE)
        user.version += 1

    async def school_users_with_access(
        self, tenant_id: UUID, *, roles: frozenset[str], capability: str
    ) -> list[UserAccount]:
        rows = await self._s.scalars(
            select(SchoolUserRow)
            .where(
                SchoolUserRow.tenant_id == tenant_id,
                SchoolUserRow.status == UserStatus.ACTIVE.value,
                SchoolUserRow.roles.overlap(sorted(roles))
                | SchoolUserRow.capabilities.contains([capability])
                | SchoolUserRow.primary_owner.is_(True),
            )
            .order_by(SchoolUserRow.full_name, SchoolUserRow.id)
            .limit(500)
        )
        return [_school_to_domain(r) for r in rows]

    async def school_names(self, user_ids: set[UUID]) -> dict[UUID, str]:
        if not user_ids or self._scope.tenant_id is None:
            return {}
        rows = await self._s.execute(
            select(SchoolUserRow.id, SchoolUserRow.full_name).where(
                SchoolUserRow.tenant_id == self._scope.tenant_id,
                SchoolUserRow.id.in_(sorted(user_ids)),
            )
        )
        return {row[0]: row[1] for row in rows.all()}

    async def school_users_by_emails(self, emails: set[str]) -> dict[str, UserAccount]:
        if not emails or self._scope.tenant_id is None:
            return {}
        found: dict[str, UserAccount] = {}
        wanted = sorted(emails)
        for start in range(0, len(wanted), 1000):
            rows = await self._s.scalars(
                select(SchoolUserRow).where(
                    SchoolUserRow.tenant_id == self._scope.tenant_id,
                    SchoolUserRow.email.in_(wanted[start : start + 1000]),
                )
            )
            for row in rows:
                if row.email:
                    found[row.email] = _school_to_domain(row)
        return found

    async def student_names(self) -> list[tuple[UUID, str]]:
        if self._scope.tenant_id is None:
            return []
        rows = await self._s.execute(
            select(SchoolUserRow.id, SchoolUserRow.full_name).where(
                SchoolUserRow.tenant_id == self._scope.tenant_id,
                SchoolUserRow.roles.contains(["student"]),
            )
        )
        return [(row[0], row[1]) for row in rows.all()]

    async def school_users_with_roles(
        self, tenant_id: UUID, roles: frozenset[str]
    ) -> list[UserAccount]:
        if not roles:
            return []
        rows = await self._s.scalars(
            select(SchoolUserRow)
            .where(
                SchoolUserRow.tenant_id == tenant_id,
                SchoolUserRow.roles.overlap(sorted(roles)),
                SchoolUserRow.status == UserStatus.ACTIVE.value,
            )
            .order_by(SchoolUserRow.full_name, SchoolUserRow.id)
            .limit(5000)
        )
        return [_school_to_domain(r) for r in rows]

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
        stmt = (
            select(SchoolUserRow)
            .where(SchoolUserRow.tenant_id == tenant_id)
            .order_by(SchoolUserRow.id.desc())
            .limit(limit + 1)
        )
        if within is not None:
            stmt = stmt.where(_within(tenant_id, within))
        if role:
            stmt = stmt.where(SchoolUserRow.roles.contains([role]))
        if any_roles is not None:
            stmt = stmt.where(SchoolUserRow.roles.overlap(sorted(any_roles)))
        if active_only:
            stmt = stmt.where(SchoolUserRow.status == UserStatus.ACTIVE.value)
        if search:
            pattern = f"%{search.replace('%', '').replace('_', '')}%"
            by_admission = exists().where(
                SchoolUserProfileRow.tenant_id == SchoolUserRow.tenant_id,
                SchoolUserProfileRow.user_id == SchoolUserRow.id,
                SchoolUserProfileRow.admission_no == search.strip().upper(),
            )
            stmt = stmt.where(
                or_(
                    SchoolUserRow.full_name.ilike(pattern),
                    SchoolUserRow.email.ilike(pattern),
                    by_admission,
                )
            )
        if cursor:
            try:
                after = UUID(bytes=base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            except (ValueError, TypeError) as exc:
                raise ValidationFailed("Cursor is not valid.", details={"field": "cursor"}) from exc
            stmt = stmt.where(SchoolUserRow.id < after)
        rows = list((await self._s.scalars(stmt)).all())
        more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = (
            base64.urlsafe_b64encode(rows[-1].id.bytes).decode().rstrip("=")
            if more and rows
            else None
        )
        return Page(items=[_school_to_domain(r) for r in rows], next_cursor=next_cursor)


def _within(tenant_id: UUID, f: SectionFilter) -> ColumnElement[bool]:
    u = SchoolUserRow
    in_section = exists().where(
        SectionStaffRow.tenant_id == tenant_id,
        SectionStaffRow.user_id == u.id,
        SectionStaffRow.section_id.in_(f.section_ids or [UUID(int=0)]),
    )
    in_any_section = exists().where(
        SectionStaffRow.tenant_id == tenant_id, SectionStaffRow.user_id == u.id
    )
    family = ["student", "parent"]
    whole_school_staff = and_(
        not_(u.roles.overlap(list(f.section_roles) + family)),
        not_(in_any_section),
    )
    if f.session_id is None or not f.levels:
        return or_(in_section, whole_school_staff)
    enrolled = (
        select(EnrolmentRow.student_id)
        .join(
            SchoolClassRow,
            and_(
                SchoolClassRow.tenant_id == EnrolmentRow.tenant_id,
                SchoolClassRow.id == EnrolmentRow.class_id,
            ),
        )
        .where(
            EnrolmentRow.tenant_id == tenant_id,
            EnrolmentRow.session_id == f.session_id,
            EnrolmentRow.status == "active",
            SchoolClassRow.grade_level.in_(f.levels),
        )
    )
    student_here = and_(u.roles.contains(["student"]), u.id.in_(enrolled))
    guardian_here = and_(
        u.roles.contains(["parent"]),
        exists().where(
            GuardianLinkRow.tenant_id == tenant_id,
            GuardianLinkRow.parent_id == u.id,
            GuardianLinkRow.student_id.in_(enrolled),
        ),
    )
    return or_(in_section, whole_school_staff, student_here, guardian_here)


class SqlPeopleImportRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    async def add(self, record: PeopleImportRecord) -> bool:
        stmt = (
            pg_insert(PeopleImportRow)
            .values(
                tenant_id=record.tenant_id,
                id=record.id,
                kind=record.kind.value,
                created_by=record.created_by,
                created_at=record.created_at,
                file_name=record.file_name,
                rows=record.rows,
                people_created=record.people_created,
                links_added=record.links_added,
                enrolled=record.enrolled,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "id"])
            .returning(PeopleImportRow.id)
        )
        return (await self._s.scalar(stmt)) is not None

    async def recent(self, limit: int) -> list[PeopleImportRecord]:
        if self._scope.tenant_id is None:
            return []
        rows = await self._s.scalars(
            select(PeopleImportRow)
            .where(PeopleImportRow.tenant_id == self._scope.tenant_id)
            .order_by(PeopleImportRow.created_at.desc(), PeopleImportRow.id)
            .limit(limit)
        )
        return [
            PeopleImportRecord(
                tenant_id=r.tenant_id,
                id=r.id,
                kind=ImportKind(r.kind),
                created_by=r.created_by,
                created_at=r.created_at,
                file_name=r.file_name,
                rows=r.rows,
                people_created=r.people_created,
                links_added=r.links_added,
                enrolled=r.enrolled,
            )
            for r in rows
        ]


class SqlInviteRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(self, invite: UserInvite) -> None:
        self._s.add(
            UserInviteRow(
                tenant_id=invite.tenant_id,
                id=invite.id,
                user_id=invite.user_id,
                token_hash=invite.token_hash,
                expires_at=invite.expires_at,
            )
        )
        await self._s.flush()

    async def get_by_token_hash(self, tenant_id: UUID, token_hash: str) -> UserInvite | None:
        row = await self._s.scalar(
            select(UserInviteRow)
            .where(UserInviteRow.tenant_id == tenant_id, UserInviteRow.token_hash == token_hash)
            .with_for_update()
        )
        if row is None:
            return None
        return UserInvite(
            id=row.id,
            tenant_id=row.tenant_id,
            user_id=row.user_id,
            token_hash=row.token_hash,
            expires_at=row.expires_at,
            accepted_at=row.accepted_at,
        )

    async def expire_open(self, user_id: UUID, now: datetime) -> None:
        """Retire every unused invitation of the person (a new one replaces them)."""
        await self._s.execute(
            update(UserInviteRow)
            .where(
                UserInviteRow.user_id == user_id,
                UserInviteRow.accepted_at.is_(None),
                UserInviteRow.expires_at > now,
            )
            .values(expires_at=now)
            .execution_options(synchronize_session=False)
        )

    async def save(self, invite: UserInvite) -> None:
        await self._s.execute(
            update(UserInviteRow)
            .where(UserInviteRow.tenant_id == invite.tenant_id, UserInviteRow.id == invite.id)
            .values(accepted_at=invite.accepted_at)
        )


def _session_to_domain(row: AuthSessionRow) -> RefreshSession:
    return RefreshSession(
        id=row.id,
        family_id=row.family_id,
        user_id=row.user_id,
        realm=Realm(row.realm),
        tenant_id=row.tenant_id,
        token_hash=row.token_hash,
        issued_at=row.issued_at,
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
        replaced_by=row.replaced_by,
        user_agent=row.user_agent,
        ip_address=str(row.ip_address) if row.ip_address else None,
    )


class SqlRefreshSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_by_token_hash(self, token_hash: str) -> RefreshSession | None:
        row = await self._s.scalar(
            select(AuthSessionRow).where(AuthSessionRow.token_hash == token_hash).with_for_update()
        )
        return _session_to_domain(row) if row else None

    async def add(self, session: RefreshSession) -> None:
        self._s.add(
            AuthSessionRow(
                id=session.id,
                family_id=session.family_id,
                user_id=session.user_id,
                realm=session.realm.value,
                tenant_id=session.tenant_id,
                token_hash=session.token_hash,
                issued_at=session.issued_at,
                expires_at=session.expires_at,
                user_agent=session.user_agent,
                ip_address=session.ip_address,
            )
        )
        await self._s.flush()

    async def save(self, session: RefreshSession) -> None:
        await self._s.execute(
            update(AuthSessionRow)
            .where(AuthSessionRow.id == session.id)
            .values(
                last_used_at=session.last_used_at,
                revoked_at=session.revoked_at,
                replaced_by=session.replaced_by,
            )
            .execution_options(synchronize_session=False)
        )

    async def revoke_family(self, family_id: UUID, now: datetime) -> int:
        result = await self._s.execute(
            update(AuthSessionRow)
            .where(AuthSessionRow.family_id == family_id, AuthSessionRow.revoked_at.is_(None))
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount)  # type: ignore[attr-defined]

    async def active_for_user(self, user_id: UUID, now: datetime) -> list[SessionSummary]:
        a = AuthSessionRow
        started = (
            select(a.family_id, func.min(a.issued_at).label("started_at"))
            .where(a.user_id == user_id)
            .group_by(a.family_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(a, started.c.started_at)
                .join(started, started.c.family_id == a.family_id)
                .where(
                    a.user_id == user_id,
                    a.revoked_at.is_(None),
                    a.replaced_by.is_(None),
                    a.expires_at > now,
                )
                .order_by(a.issued_at.desc())
            )
        ).all()
        return [
            SessionSummary(
                family_id=row.family_id,
                started_at=started_at,
                last_active_at=row.last_used_at or row.issued_at,
                expires_at=row.expires_at,
                user_agent=row.user_agent,
                ip_address=str(row.ip_address) if row.ip_address else None,
            )
            for row, started_at in rows
        ]

    async def revoke_all_for_user(
        self, user_id: UUID, now: datetime, *, keep_family: UUID | None = None
    ) -> set[UUID]:
        """Revoke every session of the person (except ``keep_family``); returns the families
        that were still open, so their access tokens can be refused too."""
        a = AuthSessionRow
        stmt = (
            update(a)
            .where(a.user_id == user_id, a.revoked_at.is_(None))
            .values(revoked_at=now)
            .returning(a.family_id)
            .execution_options(synchronize_session=False)
        )
        if keep_family is not None:
            stmt = stmt.where(a.family_id != keep_family)
        return set((await self._s.scalars(stmt)).all())


class SqlMfaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, user_id: UUID) -> TotpFactor | None:
        row = await self._s.get(PlatformMfaFactorRow, user_id, with_for_update=True)
        if row is None:
            return None
        return TotpFactor(
            id=row.id,
            user_id=row.user_id,
            secret_ciphertext=row.secret_ciphertext,
            created_at=row.created_at,
            confirmed_at=row.confirmed_at,
            last_used_step=row.last_used_step,
            recovery_code_hashes=list(row.recovery_code_hashes),
        )

    async def upsert(self, factor: TotpFactor) -> None:
        values = {
            "id": factor.id,
            "secret_ciphertext": factor.secret_ciphertext,
            "created_at": factor.created_at,
            "confirmed_at": factor.confirmed_at,
            "last_used_step": factor.last_used_step,
            "recovery_code_hashes": list(factor.recovery_code_hashes),
        }
        stmt = pg_insert(PlatformMfaFactorRow).values(user_id=factor.user_id, **values)
        await self._s.execute(stmt.on_conflict_do_update(index_elements=["user_id"], set_=values))

    async def delete(self, user_id: UUID) -> None:
        await self._s.execute(
            sa_delete(PlatformMfaFactorRow).where(PlatformMfaFactorRow.user_id == user_id)
        )


class SqlSchoolMfaRepository:
    """School users' factors. Reads and writes stay inside the current tenant (RLS)."""

    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("School MFA needs a tenant scope.")
        return self._scope.tenant_id

    async def get(self, user_id: UUID) -> TotpFactor | None:
        row = await self._s.get(SchoolMfaFactorRow, (self._tid, user_id), with_for_update=True)
        if row is None:
            return None
        return TotpFactor(
            id=row.id,
            user_id=row.user_id,
            secret_ciphertext=row.secret_ciphertext,
            created_at=row.created_at,
            confirmed_at=row.confirmed_at,
            last_used_step=row.last_used_step,
            recovery_code_hashes=list(row.recovery_code_hashes),
        )

    async def upsert(self, factor: TotpFactor) -> None:
        values = {
            "id": factor.id,
            "secret_ciphertext": factor.secret_ciphertext,
            "created_at": factor.created_at,
            "confirmed_at": factor.confirmed_at,
            "last_used_step": factor.last_used_step,
            "recovery_code_hashes": list(factor.recovery_code_hashes),
        }
        stmt = pg_insert(SchoolMfaFactorRow).values(
            tenant_id=self._tid, user_id=factor.user_id, **values
        )
        await self._s.execute(
            stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_=values)
        )

    async def delete(self, user_id: UUID) -> None:
        await self._s.execute(
            sa_delete(SchoolMfaFactorRow).where(
                SchoolMfaFactorRow.tenant_id == self._tid, SchoolMfaFactorRow.user_id == user_id
            )
        )


def _link(row: GuardianLinkRow) -> GuardianLink:
    return GuardianLink(
        tenant_id=row.tenant_id,
        parent_id=row.parent_id,
        student_id=row.student_id,
        relationship=Relationship(row.relationship),
        created_by=row.created_by,
        created_at=row.created_at,
    )


class SqlGuardianRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Guardian links need a tenant scope.")
        return self._scope.tenant_id

    async def add(self, link: GuardianLink) -> bool:
        stmt = (
            pg_insert(GuardianLinkRow)
            .values(
                tenant_id=self._tid,
                parent_id=link.parent_id,
                student_id=link.student_id,
                relationship=link.relationship.value,
                created_by=link.created_by,
                created_at=link.created_at,
            )
            .on_conflict_do_nothing()
            .returning(GuardianLinkRow.parent_id)
        )
        return (await self._s.execute(stmt)).first() is not None

    async def remove(self, parent_id: UUID, student_id: UUID) -> bool:
        result = await self._s.execute(
            sa_delete(GuardianLinkRow)
            .where(
                GuardianLinkRow.tenant_id == self._tid,
                GuardianLinkRow.parent_id == parent_id,
                GuardianLinkRow.student_id == student_id,
            )
            .returning(GuardianLinkRow.parent_id)
        )
        return result.first() is not None

    async def guardians_of(self, student_id: UUID) -> list[GuardianLink]:
        rows = await self._s.scalars(
            select(GuardianLinkRow)
            .where(GuardianLinkRow.tenant_id == self._tid, GuardianLinkRow.student_id == student_id)
            .order_by(GuardianLinkRow.created_at)
        )
        return [_link(r) for r in rows]

    async def guardians_of_many(self, student_ids: set[UUID]) -> dict[UUID, set[UUID]]:
        if not student_ids:
            return {}
        rows = await self._s.execute(
            select(GuardianLinkRow.student_id, GuardianLinkRow.parent_id).where(
                GuardianLinkRow.tenant_id == self._tid, GuardianLinkRow.student_id.in_(student_ids)
            )
        )
        found: dict[UUID, set[UUID]] = {}
        for student_id, parent_id in rows.all():
            found.setdefault(student_id, set()).add(parent_id)
        return found

    async def children_of(self, parent_id: UUID) -> list[GuardianLink]:
        rows = await self._s.scalars(
            select(GuardianLinkRow)
            .where(GuardianLinkRow.tenant_id == self._tid, GuardianLinkRow.parent_id == parent_id)
            .order_by(GuardianLinkRow.created_at)
        )
        return [_link(r) for r in rows]

    async def is_guardian(self, parent_id: UUID, student_id: UUID) -> bool:
        found = await self._s.scalar(
            select(GuardianLinkRow.parent_id).where(
                GuardianLinkRow.tenant_id == self._tid,
                GuardianLinkRow.parent_id == parent_id,
                GuardianLinkRow.student_id == student_id,
            )
        )
        return found is not None


def _profile(row: SchoolUserProfileRow) -> PersonProfile:
    return PersonProfile(
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        admission_no=row.admission_no,
        gender=Gender(row.gender) if row.gender else None,
        date_of_birth=row.date_of_birth,
        phone=row.phone,
        address=row.address,
        updated_at=row.updated_at,
    )


class SqlProfileRepository:
    def __init__(self, session: AsyncSession, scope: ScopeState) -> None:
        self._s = session
        self._scope = scope

    @property
    def _tid(self) -> UUID:
        if self._scope.tenant_id is None:
            raise RuntimeError("Profiles need a tenant scope.")
        return self._scope.tenant_id

    async def get(self, user_id: UUID) -> PersonProfile | None:
        row = await self._s.get(SchoolUserProfileRow, (self._tid, user_id))
        return _profile(row) if row else None

    async def many(self, user_ids: set[UUID]) -> dict[UUID, PersonProfile]:
        if not user_ids:
            return {}
        rows = await self._s.scalars(
            select(SchoolUserProfileRow).where(
                SchoolUserProfileRow.tenant_id == self._tid,
                SchoolUserProfileRow.user_id.in_(user_ids),
            )
        )
        return {r.user_id: _profile(r) for r in rows}

    async def save(self, profile: PersonProfile) -> None:
        values = {
            "admission_no": profile.admission_no,
            "gender": profile.gender.value if profile.gender else None,
            "date_of_birth": profile.date_of_birth,
            "phone": profile.phone,
            "address": profile.address,
            "updated_at": profile.updated_at,
        }
        stmt = pg_insert(SchoolUserProfileRow).values(
            tenant_id=self._tid, user_id=profile.user_id, **values
        )
        try:
            async with self._s.begin_nested():
                await self._s.execute(
                    stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_=values)
                )
        except IntegrityError as exc:
            if "uq_school_user_profiles_admission" in str(exc.orig):
                raise Conflict(
                    "Another student already has this admission number.",
                    code="admission_no_taken",
                    details={"field": "admission_no"},
                ) from exc
            raise

    async def user_by_admission_no(self, admission_no: str) -> UUID | None:
        return await self._s.scalar(
            select(SchoolUserProfileRow.user_id).where(
                SchoolUserProfileRow.tenant_id == self._tid,
                SchoolUserProfileRow.admission_no == admission_no.strip().upper(),
            )
        )

    async def users_by_admission_nos(self, admission_nos: set[str]) -> dict[str, UUID]:
        if not admission_nos:
            return {}
        found: dict[str, UUID] = {}
        wanted = sorted({n.strip().upper() for n in admission_nos})
        for start in range(0, len(wanted), 1000):
            rows = await self._s.execute(
                select(SchoolUserProfileRow.admission_no, SchoolUserProfileRow.user_id).where(
                    SchoolUserProfileRow.tenant_id == self._tid,
                    SchoolUserProfileRow.admission_no.in_(wanted[start : start + 1000]),
                )
            )
            for number, user_id in rows.all():
                if number:
                    found[number] = user_id
        return found

    async def admission_pattern(self) -> AdmissionPattern:
        row = await self._s.get(AdmissionSettingsRow, self._tid)
        if row is None:
            return AdmissionPattern()
        return AdmissionPattern(
            prefix=row.prefix,
            year=YearStyle(row.year_style),
            separator=row.separator,
            digits=row.digits,
            restart_yearly=row.restart_yearly,
        )

    async def save_admission_pattern(self, pattern: AdmissionPattern) -> None:
        values = {
            "prefix": pattern.prefix,
            "year_style": pattern.year.value,
            "separator": pattern.separator,
            "digits": pattern.digits,
            "restart_yearly": pattern.restart_yearly,
        }
        stmt = pg_insert(AdmissionSettingsRow).values(tenant_id=self._tid, **values)
        await self._s.execute(stmt.on_conflict_do_update(index_elements=["tenant_id"], set_=values))

    async def last_admission_number(self, key: int) -> int:
        row = await self._s.get(AdmissionCounterRow, (self._tid, key))
        return row.last_number if row is not None else 0

    async def set_admission_counter(self, key: int, last_number: int) -> None:
        if last_number < 1:
            await self._s.execute(
                sa_delete(AdmissionCounterRow).where(
                    AdmissionCounterRow.tenant_id == self._tid, AdmissionCounterRow.year == key
                )
            )
            return
        stmt = pg_insert(AdmissionCounterRow).values(
            tenant_id=self._tid, year=key, last_number=last_number
        )
        await self._s.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "year"], set_={"last_number": last_number}
            )
        )

    async def next_admission_number(self, year: int) -> int:
        stmt = (
            pg_insert(AdmissionCounterRow)
            .values(tenant_id=self._tid, year=year, last_number=1)
            .on_conflict_do_update(
                index_elements=["tenant_id", "year"],
                set_={"last_number": AdmissionCounterRow.last_number + 1},
            )
            .returning(AdmissionCounterRow.last_number)
        )
        return int((await self._s.execute(stmt)).scalar_one())
