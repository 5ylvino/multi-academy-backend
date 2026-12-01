"""Looking after school accounts once they exist: change a person's name, roles or sections,
close the account of someone who has left (and reopen it), and send a fresh invitation.

Role and access changes sign the person out everywhere, so the new rights apply at once rather
than when their 15-minute access token runs out. Nobody can change their own roles or close
their own account, and the school owner always stays director.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.domain.identity.events import UserInvited
from app.domain.identity.invite import UserInvite
from app.domain.identity.permissions import parse_school_roles, validate_custom_capabilities
from app.domain.identity.roles import Realm
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import InvalidStateTransition, NotFound, PermissionDenied
from app.use_cases.academics.sections import resolve_assignment, sectioned_roles
from app.use_cases.identity.manage_school_users import PRIVILEGED_ROLES, SchoolUserView
from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    Clock,
    Scope,
    SecretGenerator,
    SecretHasher,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

_TARGET = "school_user"


@dataclass(frozen=True, slots=True)
class UpdateSchoolUserCommand:
    full_name: str | None = None
    roles: list[str] | None = None
    capabilities: list[str] | None = None
    #: Needed when the new roles work in a section and the school has more than one.
    section_ids: list[UUID] | None = None


class SchoolUserLifecycle:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        revocations: SessionRevocations,
        secrets: SecretGenerator,
        secret_hasher: SecretHasher,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._revocations = revocations
        self._secrets = secrets
        self._secret_hasher = secret_hasher

    @staticmethod
    async def _target(uow: UnitOfWork, user_id: UUID) -> UserAccount:
        user = await uow.users.get(user_id)
        if user is None or user.realm is not Realm.SCHOOL:
            raise NotFound("User not found.")
        return user

    @staticmethod
    def _guard_power(actor: Principal, roles: frozenset[str], capabilities: frozenset[str]) -> None:
        if (roles & PRIVILEGED_ROLES or capabilities) and not actor.permissions.allows(
            "roles:assign"
        ):
            raise PermissionDenied(
                "Only school leaders with role-assignment rights can grant these roles "
                "or capabilities.",
                details={"missing": ["roles:assign"]},
            )

    async def update(
        self, actor: Principal, user_id: UUID, cmd: UpdateSchoolUserCommand
    ) -> SchoolUserView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:update")
        now = self._clock.now()
        ended: set[UUID] = set()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._target(uow, user_id)
            before = {
                "full_name": user.full_name,
                "roles": sorted(user.roles),
                "capabilities": sorted(user.capabilities),
            }
            if cmd.full_name is not None:
                user.rename(cmd.full_name)
            access_changed = False
            if cmd.roles is not None or cmd.capabilities is not None:
                roles = (
                    frozenset(r.value for r in parse_school_roles(cmd.roles))
                    if cmd.roles is not None
                    else user.roles
                )
                capabilities = (
                    validate_custom_capabilities(cmd.capabilities)
                    if cmd.capabilities is not None
                    else user.capabilities
                )
                access_changed = roles != user.roles or capabilities != user.capabilities
                if access_changed:
                    if user.id == actor.user_id:
                        raise PermissionDenied(
                            "Ask another administrator to change your own roles.",
                            code="own_roles",
                        )
                    # Taking power away needs the same right as handing it out.
                    self._guard_power(actor, roles ^ user.roles, capabilities ^ user.capabilities)
                    user.change_access(roles, capabilities)
            sections_before = await uow.sections.sections_of(user.id)
            if access_changed or cmd.section_ids is not None:
                ids = cmd.section_ids
                if ids is None and user.roles & await sectioned_roles(uow):
                    # Still works in a section: keep the current ones (re-checked for fit).
                    ids = sorted(sections_before) or None
                chosen = await resolve_assignment(uow, user.roles, ids)
                await uow.sections.assign(
                    user.id, {s.id for s in chosen}, by=actor.user_id, now=now
                )
                access_changed = access_changed or {s.id for s in chosen} != sections_before
            await uow.users.save(user)
            after = {
                "full_name": user.full_name,
                "roles": sorted(user.roles),
                "capabilities": sorted(user.capabilities),
            }
            if access_changed:
                ended = await uow.sessions.revoke_all_for_user(user.id, now)
            uow.audit(
                audit.by(
                    actor,
                    "school_user.updated",
                    target_type=_TARGET,
                    target_id=user.id,
                    changes=audit.changes(before, after),
                    sessions_ended=len(ended),
                )
            )
            await uow.commit()
        await self._revocations.revoke(ended)
        return SchoolUserView.of(user)

    async def deactivate(self, actor: Principal, user_id: UUID, *, reason: str) -> SchoolUserView:
        """Close the account of someone who has left. Their records stay; they can't sign in."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:update")
        if user_id == actor.user_id:
            raise PermissionDenied("You can't close your own account.", code="own_account")
        clean = " ".join(reason.split())
        now = self._clock.now()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._target(uow, user_id)
            if user.primary_owner:
                raise PermissionDenied(
                    "The school owner's account can't be closed.", code="owner_account"
                )
            if user.status is UserStatus.DISABLED:
                raise InvalidStateTransition("This account is already closed.")
            if user.roles & PRIVILEGED_ROLES and not actor.permissions.allows("roles:assign"):
                raise PermissionDenied(
                    "Only school leaders with role-assignment rights can close this account.",
                    details={"missing": ["roles:assign"]},
                )
            user.disable()
            await uow.users.save(user)
            await uow.invites.expire_open(user.id, now)
            ended = await uow.sessions.revoke_all_for_user(user.id, now)
            uow.audit(
                audit.by(
                    actor,
                    "school_user.deactivated",
                    target_type=_TARGET,
                    target_id=user.id,
                    reason=clean or None,
                    sessions_ended=len(ended),
                )
            )
            await uow.commit()
        await self._revocations.revoke(ended)
        return SchoolUserView.of(user)

    async def reactivate(self, actor: Principal, user_id: UUID) -> SchoolUserView:
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:update")
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._target(uow, user_id)
            if user.status is not UserStatus.DISABLED:
                raise InvalidStateTransition("This account is open.")
            if user.roles & PRIVILEGED_ROLES and not actor.permissions.allows("roles:assign"):
                raise PermissionDenied(
                    "Only school leaders with role-assignment rights can reopen this account.",
                    details={"missing": ["roles:assign"]},
                )
            # Someone who never accepted their invitation goes back to waiting for one.
            # Students without an email sign in with the password the school gave them instead.
            never_signed_in = user.last_login_at is None and user.email is not None
            user.enable()
            if never_signed_in:
                user.status = UserStatus.PENDING
            await uow.users.save(user)
            uow.audit(
                audit.by(actor, "school_user.reactivated", target_type=_TARGET, target_id=user.id)
            )
            await uow.commit()
        return SchoolUserView.of(user)

    async def resend_invite(self, actor: Principal, user_id: UUID) -> SchoolUserView:
        """A fresh 7-day link; earlier links stop working."""
        actor.require_realm(Realm.SCHOOL)
        actor.require("users:create")
        now = self._clock.now()
        token = self._secrets.token()
        async with self._uow_factory(Scope.tenant(actor.school_tenant_id)) as uow:
            user = await self._target(uow, user_id)
            if user.email is None:
                raise InvalidStateTransition(
                    "This student has no email address. Reset their password instead.",
                    code="no_email",
                )
            if user.status is not UserStatus.PENDING:
                raise InvalidStateTransition(
                    "This person has already set their password.", code="invite_not_pending"
                )
            tenant = await uow.tenants.get(actor.school_tenant_id)
            if tenant is None:
                raise NotFound("School not found.")
            await uow.invites.expire_open(user.id, now)
            await uow.invites.add(
                UserInvite.issue(
                    tenant_id=tenant.id,
                    user_id=user.id,
                    token_hash=self._secret_hasher.hash(token),
                    now=now,
                )
            )
            uow.publish(
                UserInvited(
                    tenant_id=tenant.id,
                    user_id=user.id,
                    email=user.email.value,
                    full_name=user.full_name,
                    school_name=tenant.name,
                    school_slug=tenant.slug.value,
                    token=token,
                )
            )
            uow.audit(
                audit.by(actor, "school_user.invite_resent", target_type=_TARGET, target_id=user.id)
            )
            await uow.commit()
        return SchoolUserView.of(user)
