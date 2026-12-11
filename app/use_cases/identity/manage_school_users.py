"""School user management: invite people, accept invitations, list and look up users."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.identity.events import UserInvited
from app.domain.identity.invite import UserInvite
from app.domain.identity.password_policy import validate_password
from app.domain.identity.permissions import parse_school_roles, validate_custom_capabilities
from app.domain.identity.repositories import SectionFilter
from app.domain.identity.roles import Realm, SchoolRole
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.domain.shared.value_objects import EmailAddress, Page, Slug
from app.use_cases.academics.sections import (
    FAMILY_ROLES,
    SECTION_ROLES,
    resolve_assignment,
    scope_of,
)
from app.use_cases.identity.mfa import (
    ChallengePurpose,
    MfaChallenge,
    MfaChallenges,
    mfa_required,
)
from app.use_cases.identity.session_issuer import ClientInfo, IssuedSession, SessionIssuer
from app.use_cases.shared import audit
from app.use_cases.shared.pagination import clamp_limit
from app.use_cases.shared.ports import (
    AuditEntry,
    Clock,
    PasswordHasher,
    RateLimiter,
    Scope,
    SecretGenerator,
    SecretHasher,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

#: Assigning these roles hands out administrative power, so it needs ``roles:assign``.
PRIVILEGED_ROLES = frozenset(
    {SchoolRole.DIRECTOR, SchoolRole.SCHOOL_ADMIN, SchoolRole.IT_ADMIN, SchoolRole.BURSAR}
)
_UNUSABLE_PASSWORD = "!invite-pending"  # noqa: S105 - not a hash any password can match


@dataclass(frozen=True, slots=True)
class SchoolUserView:
    id: UUID
    email: str | None
    full_name: str
    roles: list[str]
    capabilities: list[str]
    status: str
    last_login_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, user: UserAccount) -> SchoolUserView:
        return cls(
            id=user.id,
            email=user.email.value if user.email else None,
            full_name=user.full_name,
            roles=sorted(user.roles),
            capabilities=sorted(user.capabilities),
            status=user.status.value,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )


@dataclass(frozen=True, slots=True)
class SchoolUserLookup:
    """Just enough to pick someone in a form: no email, sign-in history or capabilities."""

    id: UUID
    full_name: str
    roles: list[str]
    status: str

    @classmethod
    def of(cls, user: UserAccount) -> SchoolUserLookup:
        return cls(
            id=user.id, full_name=user.full_name, roles=sorted(user.roles), status=user.status.value
        )


@dataclass(frozen=True, slots=True)
class InviteSchoolUserCommand:
    email: str
    full_name: str
    roles: list[str]
    capabilities: list[str]
    #: The sections a head, teacher or section staff member works in. A school with a single
    #: section fills this in itself.
    section_ids: list[UUID] | None = None


class InviteSchoolUser:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        secret_hasher: SecretHasher,
        secrets: SecretGenerator,
        clock: Clock,
    ) -> None:
        self._uow_factory = uow_factory
        self._secret_hasher = secret_hasher
        self._secrets = secrets
        self._clock = clock

    async def __call__(self, actor: Principal, cmd: InviteSchoolUserCommand) -> SchoolUserView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:create")
        tenant_id = actor.school_tenant_id
        roles = parse_school_roles(cmd.roles)
        capabilities = validate_custom_capabilities(cmd.capabilities)
        if (roles & PRIVILEGED_ROLES or capabilities) and not actor.permissions.allows(
            "roles:assign"
        ):
            raise PermissionDenied(
                "Only school leaders with role-assignment rights can grant these roles "
                "or capabilities.",
                details={"missing": ["roles:assign"]},
            )
        if not cmd.full_name.strip():
            raise ValidationFailed("Enter the person's name.", details={"field": "full_name"})
        email = EmailAddress(cmd.email)
        now = self._clock.now()
        token = self._secrets.token()

        async with self._uow_factory(Scope.tenant(tenant_id)) as uow:
            tenant = await uow.tenants.get(tenant_id)
            if tenant is None:
                raise NotFound("School not found.")
            if await uow.users.get_school_user_by_email(tenant_id, email) is not None:
                raise Conflict(
                    "Someone at this school already uses this email.", details={"field": "email"}
                )
            user = UserAccount.create(
                realm=Realm.SCHOOL,
                tenant_id=tenant_id,
                email=email,
                full_name=cmd.full_name,
                password_hash=_UNUSABLE_PASSWORD,
                roles=frozenset(r.value for r in roles),
                capabilities=capabilities,
                status=UserStatus.PENDING,
                now=now,
            )
            await uow.users.add(user)
            uow.track(user)
            sections = await resolve_assignment(uow, user.roles, cmd.section_ids)
            if sections:
                await uow.sections.assign(
                    user.id, {sec.id for sec in sections}, by=actor.user_id, now=now
                )
            await uow.invites.add(
                UserInvite.issue(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    token_hash=self._secret_hasher.hash(token),
                    now=now,
                )
            )
            uow.publish(
                UserInvited(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    email=email.value,
                    full_name=user.full_name,
                    school_name=tenant.name,
                    school_slug=tenant.slug.value,
                    token=token,
                )
            )
            uow.audit(
                AuditEntry(
                    action="school_user.invited",
                    actor_id=actor.user_id,
                    actor_realm=Realm.SCHOOL,
                    tenant_id=tenant_id,
                    target_type="school_user",
                    target_id=str(user.id),
                    metadata={
                        "roles": sorted(user.roles),
                        "capabilities": sorted(capabilities),
                        "sections": sorted(sec.name for sec in sections),
                    },
                )
            )
            await uow.commit()
        return SchoolUserView.of(user)


@dataclass(frozen=True, slots=True)
class AcceptInviteCommand:
    school_slug: str
    token: str
    password: str
    client: ClientInfo


class AcceptInvite:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        hasher: PasswordHasher,
        secret_hasher: SecretHasher,
        issuer: SessionIssuer,
        limiter: RateLimiter,
        clock: Clock,
        mfa: MfaChallenges,
    ) -> None:
        self._mfa = mfa
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._secret_hasher = secret_hasher
        self._issuer = issuer
        self._limiter = limiter
        self._clock = clock

    async def __call__(self, cmd: AcceptInviteCommand) -> IssuedSession | MfaChallenge:
        """A session, or an MFA enrolment challenge for roles that need two-step sign-in."""
        await self._limiter.hit(f"invite:ip:{cmd.client.ip_address}", limit=20, window_seconds=600)
        now = self._clock.now()
        async with self._uow_factory(Scope.registry()) as uow:
            tenant = await uow.tenants.get_by_slug(Slug(cmd.school_slug))
            if tenant is None or not tenant.is_serving:
                raise NotFound("This invitation is not valid.")
            await uow.enter_tenant(tenant.id)
            invite = await uow.invites.get_by_token_hash(
                tenant.id, self._secret_hasher.hash(cmd.token)
            )
            if invite is None:
                raise NotFound("This invitation is not valid.")
            user = await uow.users.get(invite.user_id)
            if user is None:
                raise NotFound("This invitation is not valid.")
            validate_password(cmd.password, email=user.email.value if user.email else None)
            invite.accept(now)
            await uow.invites.save(invite)
            user.change_password_hash(await self._hasher.hash(cmd.password))
            user.activate()
            user.record_successful_sign_in(now)
            await uow.users.save(user)
            issued: IssuedSession | MfaChallenge
            if mfa_required(user):
                issued = await self._mfa.open(
                    user.id, ChallengePurpose.ENROL, realm=Realm.SCHOOL, tenant_id=tenant.id
                )
            else:
                issued, _ = await self._issuer.issue(
                    uow, user, client=cmd.client, tenant_config_version=tenant.config_version
                )
            uow.audit(
                audit.system(
                    "identity.invite_accepted",
                    target_type="user",
                    target_id=user.id,
                    tenant_id=tenant.id,
                    actor_id=user.id,
                    actor_realm=Realm.SCHOOL,
                    invite_id=str(invite.id),
                )
            )
            await uow.commit()
            return issued


@dataclass(frozen=True, slots=True)
class InvitePreview:
    school_name: str
    full_name: str
    roles: tuple[str, ...]
    state: str


class PreviewInvite:
    """Who an invitation is for and from which school, so the page can greet the person by name
    before they choose a password. Shows nothing else about them (no email, no sections)."""

    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        secret_hasher: SecretHasher,
        limiter: RateLimiter,
        clock: Clock,
    ) -> None:
        self._uow_factory = uow_factory
        self._secret_hasher = secret_hasher
        self._limiter = limiter
        self._clock = clock

    async def __call__(self, school_slug: str, token: str, ip_address: str | None) -> InvitePreview:
        await self._limiter.hit(f"invite-preview:ip:{ip_address}", limit=60, window_seconds=600)
        # Not read-only: the invite lookup locks its row (it is shared with accepting).
        async with self._uow_factory(Scope.registry()) as uow:
            tenant = await uow.tenants.get_by_slug(Slug(school_slug))
            if tenant is None or not tenant.is_serving:
                raise NotFound("This invitation is not valid.")
            await uow.enter_tenant(tenant.id)
            invite = await uow.invites.get_by_token_hash(tenant.id, self._secret_hasher.hash(token))
            user = await uow.users.get(invite.user_id) if invite else None
            if invite is None or user is None:
                raise NotFound("This invitation is not valid.")
            return InvitePreview(
                school_name=tenant.name,
                full_name=user.full_name,
                roles=tuple(sorted(user.roles)),
                state=invite.state(self._clock.now()),
            )


class ListSchoolUsers:
    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(
        self,
        actor: Principal,
        *,
        role: str | None,
        search: str | None,
        cursor: str | None,
        limit: int | None,
    ) -> Page[SchoolUserView]:
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:read")
        if role is not None:
            parse_school_roles([role])
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            scope = await scope_of(uow, actor)
            within = None
            if not scope.whole_school:
                term = await uow.academics.current_term()
                within = SectionFilter(
                    section_ids=frozenset(scope.section_ids),
                    levels=scope.levels,
                    section_roles=SECTION_ROLES,
                    session_id=term.session_id if term else None,
                )
            page = await uow.users.list_school_users(
                tenant_id,
                role=role,
                search=(search or "").strip() or None,
                cursor=cursor,
                limit=clamp_limit(limit),
                within=within,
            )
        return Page(items=[SchoolUserView.of(u) for u in page.items], next_cursor=page.next_cursor)


class LookupKind(StrEnum):
    """Who a person picker is looking for."""

    STUDENT = "student"
    PARENT = "parent"
    STAFF = "staff"
    #: The people the caller can write to: staff and parents for a member of staff, staff only
    #: (who have joined, across the school) for a parent.
    CONTACT = "contact"


STAFF_ROLES = frozenset(r.value for r in SchoolRole) - FAMILY_ROLES
LOOKUP_LIMIT = 20
_KIND_ROLES: dict[LookupKind, frozenset[str]] = {
    LookupKind.STUDENT: frozenset({SchoolRole.STUDENT.value}),
    LookupKind.PARENT: frozenset({SchoolRole.PARENT.value}),
    LookupKind.STAFF: STAFF_ROLES,
    LookupKind.CONTACT: STAFF_ROLES | {SchoolRole.PARENT.value},
}


def may_look_up(actor: Principal, kind: LookupKind) -> bool:
    """Name search for forms. The people directory (``users:read``) can find anyone; otherwise
    a person finds only who their own work needs: students with ``students:read``, parents when
    they write to families or keep student records, fellow staff when they are staff, and the
    school's staff when a parent writes to the school."""
    allows = actor.permissions.allows
    if allows("users:read"):
        return True
    is_staff = bool(set(actor.roles) & STAFF_ROLES)
    match kind:
        case LookupKind.STUDENT:
            return allows("students:read")
        case LookupKind.PARENT:
            return allows("correspondence:manage") or allows("students:update")
        case LookupKind.STAFF:
            return is_staff
        case LookupKind.CONTACT:
            parent = SchoolRole.PARENT.value in actor.roles
            return (is_staff or parent) and allows("correspondence:manage")


class LookUpSchoolUsers:
    """Find people by name or admission number for a picker, within the caller's part of the
    school. Unlike the directory it needs a search term, returns a short list and no contact
    details, so roles that must pick a student (gate, clinic, safeguarding) can use it."""

    def __init__(self, *, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def __call__(
        self,
        actor: Principal,
        *,
        kind: str,
        search: str,
        role: str | None = None,
        active_only: bool = False,
        limit: int | None = None,
    ) -> list[SchoolUserLookup]:
        actor.require_realm(Realm.SCHOOL)
        try:
            wanted = LookupKind(kind)
        except ValueError as exc:
            raise ValidationFailed("Unknown kind of person.", details={"field": "kind"}) from exc
        term = " ".join(search.split())
        if len(term) < 2:
            raise ValidationFailed("Type at least 2 characters.", details={"field": "q"})
        roles = _KIND_ROLES[wanted]
        if role is not None:
            parse_school_roles([role])
            if role not in roles:
                raise ValidationFailed(
                    "That role isn't part of this search.", details={"field": "role"}
                )
            roles = frozenset({role})
        if not may_look_up(actor, wanted):
            raise PermissionDenied("You can't look up these people.")
        # A parent writing to the school may reach any member of staff who has joined, but
        # never other parents or students (the conversation rules refuse those anyway).
        family_contact = (
            wanted is LookupKind.CONTACT
            and not set(actor.roles) & STAFF_ROLES
            and not actor.permissions.allows("users:read")
        )
        if family_contact:
            roles = roles & STAFF_ROLES
            active_only = True
            if not roles:
                raise ValidationFailed(
                    "That role isn't part of this search.", details={"field": "role"}
                )
        tenant_id = actor.school_tenant_id
        async with self._uow_factory(Scope.tenant(tenant_id), read_only=True) as uow:
            scope = await scope_of(uow, actor)
            within = None
            if not scope.whole_school and not family_contact:
                current = await uow.academics.current_term()
                within = SectionFilter(
                    section_ids=frozenset(scope.section_ids),
                    levels=scope.levels,
                    section_roles=SECTION_ROLES,
                    session_id=current.session_id if current else None,
                )
            page = await uow.users.list_school_users(
                tenant_id,
                role=None,
                search=term,
                cursor=None,
                limit=max(1, min(limit or LOOKUP_LIMIT, LOOKUP_LIMIT)),
                within=within,
                any_roles=roles,
                active_only=active_only,
            )
        return [SchoolUserLookup.of(u) for u in page.items]
