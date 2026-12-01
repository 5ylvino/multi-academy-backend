"""Account security for both realms: forgotten passwords, changing a password, and the list of
signed-in devices.

Reset links are single-use, last 30 minutes, and die as soon as the password changes in any
way (the link carries a fingerprint of the current password hash). Asking for a link never says
whether the email has an account. A reset or a change signs the person out everywhere else and
emails them, in case it wasn't them. A reset does not skip two-step verification: the person
still signs in with their second factor afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.identity.events import PasswordChanged, PasswordResetRequested
from app.domain.identity.password_policy import validate_password
from app.domain.identity.roles import Realm
from app.domain.identity.user import UserAccount, UserStatus
from app.domain.shared.errors import AuthenticationFailed, NotFound, ValidationFailed
from app.domain.shared.value_objects import EmailAddress, Slug
from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.identity.session_issuer import ClientInfo
from app.use_cases.shared import audit
from app.use_cases.shared.ports import (
    AuditEntry,
    Cache,
    Clock,
    PasswordHasher,
    RateLimiter,
    Scope,
    SecretGenerator,
    SecretHasher,
    UnitOfWork,
    UnitOfWorkFactory,
)
from app.use_cases.shared.principal import Principal

RESET_TTL_SECONDS = 30 * 60
_BAD_LINK = "This reset link has expired or was already used. Ask for a new one."


def _audit(action: str, user: UserAccount, actor_id: UUID | None, **meta: Any) -> AuditEntry:
    return AuditEntry(
        action=action,
        actor_id=actor_id,
        actor_realm=user.realm,
        tenant_id=user.tenant_id,
        target_type="user" if user.realm is Realm.SCHOOL else "platform_user",
        target_id=str(user.id),
        metadata=meta,
    )


def _changed(user: UserAccount, how: str) -> PasswordChanged:
    return PasswordChanged(
        tenant_id=user.tenant_id,
        user_id=user.id,
        realm=user.realm.value,
        email=user.email.value if user.email else None,
        full_name=user.full_name,
        how=how,
    )


@dataclass(frozen=True, slots=True)
class ForgotPasswordCommand:
    realm: Realm
    email: str
    school_slug: str | None
    client: ClientInfo


@dataclass(frozen=True, slots=True)
class ResetPasswordCommand:
    realm: Realm
    token: str
    new_password: str
    client: ClientInfo


class PasswordResets:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        hasher: PasswordHasher,
        cache: Cache,
        secrets: SecretGenerator,
        secret_hasher: SecretHasher,
        limiter: RateLimiter,
        clock: Clock,
        revocations: SessionRevocations,
    ) -> None:
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._cache = cache
        self._secrets = secrets
        self._secret_hasher = secret_hasher
        self._limiter = limiter
        self._clock = clock
        self._revocations = revocations

    def _key(self, token: str) -> str:
        return f"pwreset:token:{self._secret_hasher.hash(token)}"

    def _stamp(self, user: UserAccount) -> str:
        """Changes whenever the password does, so older links stop working."""
        return self._secret_hasher.hash(f"{user.id}:{user.password_hash}")[:24]

    async def request(self, cmd: ForgotPasswordCommand) -> None:
        """Send a reset link if the account exists. Says nothing either way."""
        email = EmailAddress(cmd.email)
        await self._limiter.hit(f"pwreset:ip:{cmd.client.ip_address}", limit=20, window_seconds=900)
        await self._limiter.hit(f"pwreset:email:{cmd.realm}:{email}", limit=5, window_seconds=3600)
        scope = Scope.platform_wide() if cmd.realm is Realm.PLATFORM else Scope.registry()
        async with self._uow_factory(scope) as uow:
            found = await self._find(uow, cmd, email)
            if found is None:
                return
            user, school_name, slug = found
            if user.status is not UserStatus.ACTIVE:
                return  # invited people use their invite; disabled accounts stay closed
            token = self._secrets.token()
            user_key = f"pwreset:user:{user.id}"
            previous = await self._cache.get_json(user_key)
            if isinstance(previous, str):
                await self._cache.delete(previous)  # only the newest link works
            key = self._key(token)
            await self._cache.set_json(
                key,
                {
                    "user_id": str(user.id),
                    "realm": user.realm.value,
                    "tenant_id": str(user.tenant_id) if user.tenant_id else None,
                    "stamp": self._stamp(user),
                },
                RESET_TTL_SECONDS,
            )
            await self._cache.set_json(user_key, key, RESET_TTL_SECONDS)
            uow.publish(
                PasswordResetRequested(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    realm=user.realm.value,
                    email=email.value,
                    full_name=user.full_name,
                    school_slug=slug,
                    school_name=school_name,
                    token=token,
                    expires_in_minutes=RESET_TTL_SECONDS // 60,
                )
            )
            uow.audit(
                _audit(
                    "identity.password_reset_requested",
                    user,
                    None,
                    ip_address=cmd.client.ip_address,
                )
            )
            await uow.commit()

    async def reset(self, cmd: ResetPasswordCommand) -> None:
        await self._limiter.hit(f"pwreset:ip:{cmd.client.ip_address}", limit=20, window_seconds=900)
        key = self._key(cmd.token)
        raw = await self._cache.get_json(key)
        if not isinstance(raw, dict) or raw.get("realm") != cmd.realm.value:
            raise AuthenticationFailed(_BAD_LINK, code="reset_link_invalid")
        tenant_id = UUID(str(raw["tenant_id"])) if raw.get("tenant_id") else None
        scope = Scope.tenant(tenant_id) if tenant_id else Scope.platform_wide()
        async with self._uow_factory(scope) as uow:
            user = await uow.users.get(UUID(str(raw["user_id"])))
            if (
                user is None
                or user.realm is not cmd.realm
                or user.status is not UserStatus.ACTIVE
                or raw.get("stamp") != self._stamp(user)
            ):
                await self._cache.delete(key)
                raise AuthenticationFailed(_BAD_LINK, code="reset_link_invalid")
            validate_password(cmd.new_password, email=user.email.value if user.email else None)
            if await self._hasher.verify(user.password_hash, cmd.new_password):
                raise ValidationFailed(
                    "Choose a password you haven't used here before.",
                    details={"field": "password"},
                )
            user.reset_password(await self._hasher.hash(cmd.new_password))
            await uow.users.save(user)
            revoked = await uow.sessions.revoke_all_for_user(user.id, self._clock.now())
            uow.publish(_changed(user, "reset"))
            uow.audit(
                _audit(
                    "identity.password_reset",
                    user,
                    user.id,
                    sessions_ended=len(revoked),
                    ip_address=cmd.client.ip_address,
                )
            )
            await uow.commit()
        await self._cache.delete(key, f"pwreset:user:{user.id}")
        await self._revocations.revoke(revoked)

    async def _find(
        self, uow: UnitOfWork, cmd: ForgotPasswordCommand, email: EmailAddress
    ) -> tuple[UserAccount, str | None, str | None] | None:
        if cmd.realm is Realm.PLATFORM:
            user = await uow.users.get_platform_user_by_email(email)
            return (user, None, None) if user else None
        if not cmd.school_slug:
            raise ValidationFailed("Choose your school.", details={"field": "school"})
        tenant = await uow.tenants.get_by_slug(Slug(cmd.school_slug))
        if tenant is None or not tenant.is_serving:
            return None
        await uow.enter_tenant(tenant.id)
        user = await uow.users.get_school_user_by_email(tenant.id, email)
        return (user, tenant.name, tenant.slug.value) if user else None


# ---- signed in -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DeviceView:
    id: UUID
    started_at: datetime
    last_active_at: datetime
    expires_at: datetime
    user_agent: str | None
    ip_address: str | None
    current: bool


class AccountSecurity:
    def __init__(
        self,
        *,
        uow_factory: UnitOfWorkFactory,
        hasher: PasswordHasher,
        limiter: RateLimiter,
        clock: Clock,
        revocations: SessionRevocations,
    ) -> None:
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._limiter = limiter
        self._clock = clock
        self._revocations = revocations

    @staticmethod
    def _scope(actor: Principal) -> Scope:
        return Scope.tenant(actor.tenant_id) if actor.tenant_id else Scope.platform_wide()

    async def change_password(self, actor: Principal, *, current: str, new: str) -> int:
        """Returns how many other devices were signed out."""
        await self._limiter.hit(f"pwchange:user:{actor.user_id}", limit=10, window_seconds=900)
        async with self._uow_factory(self._scope(actor)) as uow:
            user = await uow.users.get(actor.user_id)
            if user is None or user.realm is not actor.realm:
                raise NotFound("Account not found.")
            if not await self._hasher.verify(user.password_hash, current):
                raise AuthenticationFailed(
                    "Your current password is incorrect.", code="wrong_password"
                )
            validate_password(new, email=user.email.value if user.email else None)
            if current == new:
                raise ValidationFailed(
                    "Choose a new password, not the one you have now.",
                    details={"field": "new_password"},
                )
            user.change_password_hash(await self._hasher.hash(new))
            await uow.users.save(user)
            revoked = await uow.sessions.revoke_all_for_user(
                user.id, self._clock.now(), keep_family=actor.session_family
            )
            uow.publish(_changed(user, "changed"))
            uow.audit(
                _audit("identity.password_changed", user, user.id, sessions_ended=len(revoked))
            )
            await uow.commit()
        await self._revocations.revoke(revoked)
        return len(revoked)

    async def devices(self, actor: Principal) -> list[DeviceView]:
        async with self._uow_factory(self._scope(actor), read_only=True) as uow:
            found = await uow.sessions.active_for_user(actor.user_id, self._clock.now())
        return [
            DeviceView(
                id=s.family_id,
                started_at=s.started_at,
                last_active_at=s.last_active_at,
                expires_at=s.expires_at,
                user_agent=s.user_agent,
                ip_address=s.ip_address,
                current=s.family_id == actor.session_family,
            )
            for s in found
        ]

    async def sign_out_device(self, actor: Principal, device_id: UUID) -> None:
        now = self._clock.now()
        async with self._uow_factory(self._scope(actor)) as uow:
            mine = {s.family_id for s in await uow.sessions.active_for_user(actor.user_id, now)}
            if device_id not in mine:
                raise NotFound("That device is not signed in.")
            await uow.sessions.revoke_family(device_id, now)
            uow.audit(
                audit.by(
                    actor,
                    "identity.device_signed_out",
                    target_type="user" if actor.realm is Realm.SCHOOL else "platform_user",
                    target_id=actor.user_id,
                    current=device_id == actor.session_family,
                )
            )
            await uow.commit()
        await self._revocations.revoke([device_id])

    async def sign_out_others(self, actor: Principal) -> int:
        async with self._uow_factory(self._scope(actor)) as uow:
            revoked = await uow.sessions.revoke_all_for_user(
                actor.user_id, self._clock.now(), keep_family=actor.session_family
            )
            uow.audit(
                audit.by(
                    actor,
                    "identity.other_devices_signed_out",
                    target_type="user" if actor.realm is Realm.SCHOOL else "platform_user",
                    target_id=actor.user_id,
                    sessions_ended=len(revoked),
                )
            )
            await uow.commit()
        await self._revocations.revoke(revoked)
        return len(revoked)
